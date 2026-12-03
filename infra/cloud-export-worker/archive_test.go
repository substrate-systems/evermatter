package exportworker

import (
	"bytes"
	"context"
	"crypto/sha256"
	"io"
	"testing"

	"filippo.io/age"
)

func TestSealChecksTheExactCommittedVersion(t *testing.T) {
	owner, err := age.GenerateX25519Identity()
	if err != nil {
		t.Fatal(err)
	}

	for _, returnedVersion := range []string{"committed", "previous"} {
		t.Run(returnedVersion, func(t *testing.T) {
			plaintext := bytes.Repeat([]byte("synthetic export\n"), 5000)
			var encrypted bytes.Buffer
			state, seal, err := Seal(&encrypted, bytes.NewReader(plaintext), owner.Recipient().String())
			if err != nil {
				t.Fatal(err)
			}
			defer state.Close()
			ciphertext := encrypted.Bytes()
			if seal.Bytes != int64(len(ciphertext)) || seal.SHA256 != sha256.Sum256(ciphertext) {
				t.Fatal("pack seal differs from the spooled ciphertext")
			}
			verifyCalls := 0
			verify := func(reader io.ReaderAt, size int64) error {
				verifyCalls++
				result, err := io.ReadAll(io.NewSectionReader(reader, 0, size))
				if err == nil && !bytes.Equal(result, plaintext) {
					t.Fatal("canonical reader received different archive bytes")
				}
				return err
			}
			fetch := func(_ context.Context, offset, length int64) (CiphertextRange, error) {
				return CiphertextRange{returnedVersion, offset, seal.Bytes, ciphertext[offset : offset+length]}, nil
			}
			err = state.Verify(t.Context(), "committed", fetch, verify)
			if returnedVersion == "committed" {
				if err != nil || verifyCalls != 1 {
					t.Fatalf("verification refused the committed archive: %v", err)
				}
			} else if err == nil || verifyCalls != 0 {
				t.Fatal("another version reached canonical verification")
			}
			if err := state.Verify(t.Context(), "committed", fetch, verify); err == nil {
				t.Fatal("verification kept the transient key after the attempt")
			}
		})
	}
}

func TestCiphertextDigestIncludesTheCachedTailAfterEarlierRanges(t *testing.T) {
	ciphertext := bytes.Repeat([]byte{21, 233}, blockBytes)
	ciphertext = append(ciphertext, 70)
	requests := 0
	reader := &rangeReader{
		ctx:     t.Context(),
		version: "committed",
		size:    int64(len(ciphertext)),
		digest:  sha256.New(),
		fetch: func(_ context.Context, offset, length int64) (CiphertextRange, error) {
			requests++
			return CiphertextRange{"committed", offset, int64(len(ciphertext)), ciphertext[offset : offset+length]}, nil
		},
	}
	for _, offset := range []int64{0, 2 * blockBytes, blockBytes} {
		if _, err := reader.ReadAt(make([]byte, 1), offset); err != nil {
			t.Fatal(err)
		}
	}
	if err := reader.finish(); err != nil {
		t.Fatal(err)
	}
	expected := sha256.Sum256(ciphertext)
	if requests != 3 || !bytes.Equal(reader.digest.Sum(nil), expected[:]) {
		t.Fatalf("digest did not reuse every ordered block: %d reads", requests)
	}
}
