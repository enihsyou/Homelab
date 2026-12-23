// Exercise the native OMC decoder only against the disposable tmpfs database.
package main

import (
	"context"
	"os"
	"time"

	"github.com/oh-my-cpa/oh-my-cpa/internal/crypto"
	"github.com/oh-my-cpa/oh-my-cpa/internal/repository"
	"github.com/oh-my-cpa/oh-my-cpa/internal/usage/ingest"
)

func check(err error) {
	if err != nil {
		panic("OMC rehearsal failed")
	}
}

func main() {
	ctx := context.Background()
	key, err := crypto.New(os.Getenv("OMCPA_MASTER_KEY"))
	check(err)
	db, err := repository.Open(ctx, "/trial/copy.db", repository.WithCipher(key))
	check(err)
	defer db.Close()
	repo := repository.New(db)
	p, err := ingest.NewProcessorWithFingerprinter(repo, nil, 100, time.Second, key)
	check(err)
	_, err = p.ProcessOnce(ctx)
	check(err)
	_, err = repo.AggregateUsageFacts(ctx, 5000)
	check(err)
}
