package exportworker

import (
	"context"
	"errors"
	"hash"
	"io"
	"sync"
)

// Bound the protected relay cache independently of the archive size.
const blockBytes = 8 * 1024 * 1024

// CiphertextRange describes a provider range authenticated by the private relay.
type CiphertextRange struct {
	Version string
	Offset  int64
	Total   int64
	Bytes   []byte
}

// RangeFetcher reads one bounded range through the current protected attempt.
type RangeFetcher func(ctx context.Context, offset, length int64) (CiphertextRange, error)

type cachedBlock struct {
	start int64
	data  []byte
}

type rangeReader struct {
	mu      sync.Mutex
	ctx     context.Context
	version string
	size    int64
	fetch   RangeFetcher
	digest  hash.Hash

	block    cachedBlock
	previous cachedBlock
	hashed   int64
}

func (r *rangeReader) load(offset int64) error {
	if err := r.ctx.Err(); err != nil {
		return err
	}
	start := offset / blockBytes * blockBytes
	length := min(blockBytes, r.size-start)
	if r.block.data == nil || start != r.block.start {
		if r.previous.data != nil && start == r.previous.start {
			r.block, r.previous = r.previous, r.block
		} else {
			loaded, err := r.fetch(r.ctx, start, length)
			if err != nil {
				return err
			}
			if loaded.Offset != start || loaded.Total != r.size || loaded.Version != r.version || int64(len(loaded.Bytes)) != length {
				return errors.New("ciphertext range differs from the committed version")
			}
			r.previous, r.block = r.block, cachedBlock{start: start, data: loaded.Bytes}
		}
	}
	// The verifier can read the ZIP directory before the entries. Only extend
	// a contiguous digest so a tail read can never reorder or omit bytes.
	if start <= r.hashed && start+length > r.hashed {
		_, _ = r.digest.Write(r.block.data[r.hashed-start:])
		r.hashed = start + length
	}
	return nil
}

func (r *rangeReader) ReadAt(buf []byte, offset int64) (int, error) {
	if offset < 0 {
		return 0, errors.New("negative ciphertext range offset")
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	read := 0
	for read < len(buf) && offset < r.size {
		if err := r.load(offset); err != nil {
			return read, err
		}
		count := copy(buf[read:], r.block.data[offset-r.block.start:])
		read += count
		offset += int64(count)
	}
	if read != len(buf) {
		return read, io.EOF
	}
	return read, nil
}

func (r *rangeReader) finish() error {
	r.mu.Lock()
	defer r.mu.Unlock()
	for r.hashed < r.size {
		if err := r.load(r.hashed); err != nil {
			return err
		}
	}
	return r.ctx.Err()
}
