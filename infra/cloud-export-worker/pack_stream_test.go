package exportworker

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net"
	"testing"
	"time"

	"filippo.io/age"
)

func TestPackStreamClosesSpoolBeforeReadback(t *testing.T) {
	owner, err := age.GenerateX25519Identity()
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	worker, supervisor := net.Pipe()
	defer supervisor.Close()
	spooled, output := io.Pipe()
	defer spooled.Close()
	archive := []byte("synthetic canonical export")
	done := make(chan error, 1)
	go func() {
		done <- RunPackStream(ctx, io.NopCloser(bytes.NewReader(archive)), output, worker,
			owner.Recipient().String())
	}()
	// An uploader can't complete before the spool writer observes ciphertext EOF.
	ciphertext, err := io.ReadAll(spooled)
	if err != nil || len(ciphertext) == 0 {
		t.Fatalf("spool did not close with ciphertext: %v", err)
	}
	control := packControl{bufio.NewReaderSize(supervisor, controlFrameBytes), json.NewEncoder(supervisor)}
	seal, err := control.receive()
	digest := sha256.Sum256(ciphertext)
	if err != nil || seal.Kind != "seal" || seal.Bytes != int64(len(ciphertext)) || seal.SHA256 != hex.EncodeToString(digest[:]) {
		t.Fatalf("live seal differs from sealed spool bytes: %v", err)
	}
	if err := control.writer.Encode(packMessage{
		Kind: "readback", Version: "committed", Bytes: seal.Bytes, SHA256: seal.SHA256,
	}); err != nil {
		t.Fatal(err)
	}
	request, err := control.receive()
	if err != nil || request.Kind != "range" || request.Offset != 0 || request.Length != seal.Bytes {
		t.Fatalf("expected bounded readback from the committed version: %v", err)
	}
	if err := control.writer.Encode(packMessage{
		Kind: "ciphertext", Version: "committed", Bytes: seal.Bytes, Length: request.Length,
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := supervisor.Write(ciphertext); err != nil {
		t.Fatal(err)
	}
	canonical, err := control.receive()
	if err != nil || canonical.Kind != "canonical" || canonical.Bytes != int64(len(archive)) {
		t.Fatalf("expected the plaintext size for canonical verification: %v", err)
	}
	if err := control.writer.Encode(packMessage{Kind: "plaintext", Length: canonical.Bytes}); err != nil {
		t.Fatal(err)
	}
	plaintext, err := control.receive()
	if err != nil || plaintext.Kind != "plaintext-bytes" || plaintext.Length != canonical.Bytes {
		t.Fatalf("expected plaintext range for canonical verification: %v", err)
	}
	data := make([]byte, plaintext.Length)
	if _, err := io.ReadFull(control.reader, data); err != nil || !bytes.Equal(data, archive) {
		t.Fatalf("canonical verifier received a different archive: %v", err)
	}
	if err := control.writer.Encode(packMessage{Kind: "canonical-verified"}); err != nil {
		t.Fatal(err)
	}
	verified, err := control.receive()
	if err != nil || verified.Kind != "verified" || verified.Version != "committed" {
		t.Fatalf("expected verified committed version: %v", err)
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
}

func TestPackStreamCancellationReleasesStalledReadback(t *testing.T) {
	owner, err := age.GenerateX25519Identity()
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	worker, supervisor := net.Pipe()
	defer supervisor.Close()
	spooled, output := io.Pipe()
	defer spooled.Close()
	done := make(chan error, 1)
	go func() {
		done <- RunPackStream(ctx, io.NopCloser(bytes.NewReader([]byte("synthetic export"))), output, worker,
			owner.Recipient().String())
	}()
	if _, err := io.Copy(io.Discard, spooled); err != nil {
		t.Fatal(err)
	}
	control := packControl{reader: bufio.NewReaderSize(supervisor, controlFrameBytes)}
	if seal, err := control.receive(); err != nil || seal.Kind != "seal" {
		t.Fatalf("expected seal before cancellation: %v", err)
	}
	cancel()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("canceled attempt returned success")
		}
	case <-time.After(time.Second):
		t.Fatal("cancel did not release a worker waiting for the committed version")
	}
}
