// Package exportworker seals and verifies a single protected Cloud export.
package exportworker

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"hash"
	"io"

	"filippo.io/age"
)

// ArchiveSeal describes exactly the ciphertext that entered the multipart spool.
type ArchiveSeal struct {
	Bytes  int64
	SHA256 [sha256.Size]byte
}

// SealedArchive holds one transient file key. Verification consumes the key.
type SealedArchive struct {
	seal         ArchiveSeal
	fileKey      []byte
	prefixBytes  int64
	prefixSHA256 []byte
}

type retainedRecipient struct {
	*age.X25519Recipient
	fileKey []byte
}

type ciphertextWriter struct {
	output io.Writer
	digest hash.Hash
	bytes  int64
}

func (w *ciphertextWriter) Write(data []byte) (int, error) {
	written, err := w.output.Write(data)
	_, _ = w.digest.Write(data[:written])
	w.bytes += int64(written)
	if err == nil && written != len(data) {
		err = io.ErrShortWrite
	}
	return written, err
}

func (r *retainedRecipient) Wrap(key []byte) ([]*age.Stanza, error) {
	stanzas, err := r.X25519Recipient.Wrap(key)
	if err == nil {
		r.fileKey = bytes.Clone(key)
	}
	return stanzas, err
}

// Seal writes an age archive addressed only to the owner's X25519 recipient.
// Close or discard the returned state when the attempt ends.
func Seal(ciphertext io.Writer, plaintext io.Reader, recipient string) (*SealedArchive, ArchiveSeal, error) {
	target, err := age.ParseX25519Recipient(recipient)
	if err != nil {
		return nil, ArchiveSeal{}, errors.New("invalid export recipient")
	}
	retained := &retainedRecipient{X25519Recipient: target}
	defer func() { clear(retained.fileKey) }()
	writer := &ciphertextWriter{output: ciphertext, digest: sha256.New()}
	sealed, err := age.Encrypt(writer, retained)
	if err != nil {
		return nil, ArchiveSeal{}, err
	}
	// Encrypt writes the complete single-recipient header and nonce before
	// accepting plaintext. Authenticate that exact prefix before parsing it.
	prefixBytes := writer.bytes
	prefixSHA256 := writer.digest.Sum(nil)
	if _, err := io.Copy(sealed, plaintext); err != nil {
		return nil, ArchiveSeal{}, err
	}
	if err := sealed.Close(); err != nil {
		return nil, ArchiveSeal{}, err
	}
	seal := ArchiveSeal{Bytes: writer.bytes}
	copy(seal.SHA256[:], writer.digest.Sum(nil))
	archive := &SealedArchive{
		seal: seal, fileKey: retained.fileKey, prefixBytes: prefixBytes, prefixSHA256: prefixSHA256,
	}
	retained.fileKey = nil
	return archive, seal, nil
}

// Close discards the transient key when an attempt ends before verification.
func (a *SealedArchive) Close() {
	clear(a.fileKey)
	a.fileKey = nil
}

// Verify checks the exact ciphertext received from the protected relay and runs
// the canonical verifier over authenticated plaintext ranges from that object.
func (a *SealedArchive) Verify(
	ctx context.Context,
	version string,
	fetch RangeFetcher,
	verifyCanonical func(io.ReaderAt, int64) error,
) error {
	if len(a.fileKey) == 0 {
		return errors.New("export verification key is no longer available")
	}
	defer a.Close()
	if version == "" {
		return errors.New("export verification needs a committed version")
	}
	ciphertext := &rangeReader{ctx: ctx, version: version, size: a.seal.Bytes, fetch: fetch, digest: sha256.New()}
	prefix := make([]byte, a.prefixBytes)
	if _, err := ciphertext.ReadAt(prefix, 0); err != nil {
		return err
	}
	digest := sha256.Sum256(prefix)
	if !bytes.Equal(digest[:], a.prefixSHA256) {
		return errors.New("committed ciphertext header differs from the pack seal")
	}
	plaintext, size, err := age.DecryptReaderAt(ciphertext, a.seal.Bytes, age.NewInjectedFileKeyIdentity(a.fileKey))
	if err != nil {
		return err
	}
	if err := verifyCanonical(plaintext, size); err != nil {
		return err
	}
	if err := ciphertext.finish(); err != nil {
		return err
	}
	if !bytes.Equal(ciphertext.digest.Sum(nil), a.seal.SHA256[:]) {
		return errors.New("committed ciphertext differs from the pack seal")
	}
	return nil
}
