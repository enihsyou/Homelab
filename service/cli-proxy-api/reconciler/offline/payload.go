// Build in an Oh My CPA v0.5.1 checkout. Never print raw payloads to a terminal.
package main

import (
	"encoding/json"
	"os"
	"time"

	"github.com/oh-my-cpa/oh-my-cpa/internal/crypto"
	"github.com/oh-my-cpa/oh-my-cpa/internal/security"
	"github.com/oh-my-cpa/oh-my-cpa/internal/usage"
)

type envelope struct {
	Raw               string
	Validate          bool
	Total             int64
	Ciphertext, Nonce []byte
	Hash              string
}

func main() {
	key, err := crypto.New(os.Getenv("OMCPA_MASTER_KEY"))
	if err != nil {
		panic("missing or invalid key")
	}
	var batch []envelope
	if json.NewDecoder(os.Stdin).Decode(&batch) != nil {
		panic("bad batch")
	}
	for i, p := range batch {
		if p.Raw == "" {
			raw, err := key.Decrypt(p.Ciphertext, p.Nonce)
			if err != nil {
				panic("cannot read inbox")
			}
			batch[i] = envelope{Raw: string(raw)}
		} else {
			if p.Validate {
				event, err := usage.DecodeEventWithFingerprinter(p.Raw, "default", time.Time{}, key)
				if err != nil || event.TotalTokens != p.Total || event.TimestampMS <= 0 {
					panic("invalid reconstructed event")
				}
			}
			ct, nonce, err := key.Encrypt([]byte(p.Raw))
			if err != nil {
				panic("cannot seal inbox")
			}
			batch[i] = envelope{Ciphertext: ct, Nonce: nonce, Hash: usage.Hash(security.RedactPayload(p.Raw))}
		}
	}
	if json.NewEncoder(os.Stdout).Encode(batch) != nil {
		panic("cannot encode batch")
	}
}
