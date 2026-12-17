package repository

import (
	"bufio"
	"context"
	"crypto/rand"
	"encoding/json"
	"fmt"
	"github.com/oh-my-cpa/oh-my-cpa/internal/crypto"
	"github.com/oh-my-cpa/oh-my-cpa/internal/domain"
	"github.com/oh-my-cpa/oh-my-cpa/internal/usage"
	"math"
	"os"
	"time"
)

func checkKeeper(err error) {
	if err != nil {
		panic(err)
	}
}

// Always build the candidate database in tmpfs before publishing it.
func VerifyKeeper() {
	ctx := context.Background()
	loc := time.FixedZone("UTC+8", 8*3600)
	time.Local = loc
	master := os.Getenv("OMCPA_MASTER_KEY")
	if master == "" {
		master = rand.Text() + rand.Text()
	}
	key, err := crypto.New(master)
	checkKeeper(err)
	const path = "/work/test.db"
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		panic("expected fresh database")
	}
	db, err := Open(ctx, path, WithCipher(key))
	checkKeeper(err)
	repo := New(db)
	ct, nonce, err := key.Encrypt([]byte("offline"))
	checkKeeper(err)
	checkKeeper(repo.UpsertInstance(ctx, domain.CPAInstance{ID: "default", Name: "offline", BaseURL: "http://127.0.0.1:1", ManagementKeyCiphertext: ct, ManagementKeyNonce: nonce, Status: "unknown", CreatedAt: time.Now(), UpdatedAt: time.Now()}))
	tx, err := db.SQL.Begin()
	checkKeeper(err)
	defer tx.Rollback()
	stmt, err := tx.Prepare(usageEventInsertPrefix + usageEventPlaceholders)
	checkKeeper(err)
	scan := bufio.NewScanner(os.Stdin)
	var lo, hi int64
	for scan.Scan() {
		var meta struct {
			Created time.Time `json:"created_at"`
			Cost    *int64    `json:"nanos"`
		}
		checkKeeper(json.Unmarshal(scan.Bytes(), &meta))
		e, err := usage.DecodeEventWithFingerprinter(scan.Text(), "default", time.Time{}, key)
		checkKeeper(err)
		if lo == 0 || lo > e.TimestampMS {
			lo = e.TimestampMS
		}
		hi = max(hi, e.TimestampMS)
		price := lockedPrice{cost: meta.Cost, status: "priced"}
		if price.cost == nil {
			price.status = "legacy_unpriced"
		}
		_, err = stmt.Exec(appendUsageEventValues(nil, e, price, meta.Created.UnixMilli())...)
		checkKeeper(err)
	}
	checkKeeper(scan.Err())
	checkKeeper(stmt.Close())
	checkKeeper(tx.Commit())
	for {
		n, err := repo.AggregateUsageFacts(ctx, 5000)
		checkKeeper(err)
		if n == 0 {
			break
		}
	}
	checkKeeper(db.Close())
	db, err = Open(ctx, path, WithCipher(key))
	checkKeeper(err)
	defer db.Close()
	repo = New(db)
	n, err := repo.AggregateUsageFacts(ctx, 5000)
	checkKeeper(err)
	if n != 0 {
		panic("duplicate fold")
	}
	from := time.UnixMilli(lo).In(loc)
	from = time.Date(from.Year(), from.Month(), from.Day(), 0, 0, 0, 0, loc)
	to := time.UnixMilli(hi).In(loc)
	to = time.Date(to.Year(), to.Month(), to.Day()+1, 0, 0, 0, 0, loc)
	result, err := repo.QueryUsageFacts(ctx, UsageFactQuery{InstanceID: "default", FromMS: from.UnixMilli(), ToMS: to.UnixMilli() - 1, Calendar: &UsageCalendar{Location: loc, Unit: UsageCalendarDay}, Dimensions: []UsageDimension{UsageDimensionModel}})
	checkKeeper(err)
	f, err := os.Create("facts.json")
	checkKeeper(err)
	checkKeeper(json.NewEncoder(f).Encode(result.Rows))
	checkKeeper(f.Close())
	fmt.Println("facts / detail / re-fold", result.FactRequests, result.DetailRequests, n)
	filter := UsageEventFilter{InstanceID: "default", FromMS: lo, ToMS: hi, Limit: 500}
	f, err = os.Create("details.jsonl")
	checkKeeper(err)
	enc := json.NewEncoder(f)
	for {
		page, err := repo.ListUsageEvents(ctx, filter)
		checkKeeper(err)
		for _, r := range page.Items {
			var cost any
			if r.CostUSD != nil {
				cost = math.Round(*r.CostUSD * 1e9)
			}
			checkKeeper(enc.Encode([]any{r.ID, r.TimestampMS, r.RequestID, r.Model, r.Failed, r.Tokens.TotalTokens, cost, r.LatencyMS, r.Tokens.InputTokens, r.Tokens.OutputTokens, r.Tokens.CachedTokens, r.Tokens.ReasoningTokens, r.Tokens.CacheReadTokens, r.Tokens.CacheCreationTokens}))
		}
		if !page.HasMore {
			break
		}
		filter.Cursor = page.NextCursor
	}
	checkKeeper(f.Close())
}
