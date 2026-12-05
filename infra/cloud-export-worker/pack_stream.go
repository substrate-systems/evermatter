package exportworker

import (
	"bufio"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
)

const controlFrameBytes = 4096

type packMessage struct {
	Kind    string `json:"kind"`
	Version string `json:"version,omitempty"`
	Bytes   int64  `json:"bytes,omitempty"`
	SHA256  string `json:"sha256,omitempty"`
	Offset  int64  `json:"offset,omitempty"`
	Length  int64  `json:"length,omitempty"`
}

type packControl struct {
	reader *bufio.Reader
	writer *json.Encoder
}

func (c packControl) receive() (packMessage, error) {
	line, err := c.reader.ReadSlice('\n')
	if err != nil {
		return packMessage{}, err
	}
	var message packMessage
	if err := json.Unmarshal(line, &message); err != nil {
		return packMessage{}, errors.New("unexpected export pack control frame")
	}
	return message, nil
}

// RunPackStream serves one attempt over pipes and an inherited private socket.
// The supervisor authenticates remote ciphertext and runs canonical
// verification over the helper's plaintext ranges on the same socket.
func RunPackStream(
	ctx context.Context,
	plaintext io.ReadCloser,
	ciphertext io.WriteCloser,
	control net.Conn,
	recipient string,
) error {
	defer plaintext.Close()
	defer ciphertext.Close()
	defer control.Close()
	stop := context.AfterFunc(ctx, func() {
		_ = control.Close()
		_ = ciphertext.Close()
		_ = plaintext.Close()
	})
	defer stop()

	archive, seal, err := Seal(ciphertext, plaintext, recipient)
	if err != nil {
		return err
	}
	defer archive.Close()
	// The supervisor waits for EOF before committing its spool receipt.
	if err := ciphertext.Close(); err != nil {
		return err
	}
	wire := packControl{bufio.NewReaderSize(control, controlFrameBytes), json.NewEncoder(control)}
	digest := hex.EncodeToString(seal.SHA256[:])
	if err := wire.writer.Encode(packMessage{Kind: "seal", Bytes: seal.Bytes, SHA256: digest}); err != nil {
		return err
	}
	binding, err := wire.receive()
	if err != nil {
		return err
	}
	if binding.Kind != "readback" || binding.Version == "" || binding.Bytes != seal.Bytes || binding.SHA256 != digest {
		return errors.New("readback binding differs from the pack seal")
	}
	if err := archive.Verify(ctx, binding.Version, wire.fetch, func(reader io.ReaderAt, size int64) error {
		return wire.verify(control, reader, size)
	}); err != nil {
		return err
	}
	return wire.writer.Encode(packMessage{Kind: "verified", Version: binding.Version})
}

func (c packControl) fetch(_ context.Context, offset, length int64) (CiphertextRange, error) {
	if err := c.writer.Encode(packMessage{Kind: "range", Offset: offset, Length: length}); err != nil {
		return CiphertextRange{}, err
	}
	reply, err := c.receive()
	if err != nil {
		return CiphertextRange{}, err
	}
	if reply.Kind != "ciphertext" || reply.Offset != offset || reply.Length != length {
		return CiphertextRange{}, errors.New("ciphertext reply differs from the requested range")
	}
	data := make([]byte, length)
	if _, err := io.ReadFull(c.reader, data); err != nil {
		return CiphertextRange{}, err
	}
	return CiphertextRange{Version: reply.Version, Offset: offset, Total: reply.Bytes, Bytes: data}, nil
}

func (c packControl) verify(output io.Writer, plaintext io.ReaderAt, size int64) error {
	if err := c.writer.Encode(packMessage{Kind: "canonical", Bytes: size}); err != nil {
		return err
	}
	var buffer []byte
	for {
		request, err := c.receive()
		if err != nil {
			return err
		}
		if request.Kind == "canonical-verified" {
			return nil
		}
		if request.Kind != "plaintext" || request.Offset < 0 || request.Length <= 0 ||
			request.Length > blockBytes || request.Offset > size-request.Length {
			return errors.New("canonical verifier requested an invalid plaintext range")
		}
		if int64(cap(buffer)) < request.Length {
			buffer = make([]byte, request.Length)
		}
		chunk := buffer[:request.Length]
		// Reading a plaintext range can ask the supervisor for a nested
		// ciphertext range from the already bound provider version.
		if _, err := io.ReadFull(io.NewSectionReader(plaintext, request.Offset, request.Length), chunk); err != nil {
			return err
		}
		if err := c.writer.Encode(packMessage{Kind: "plaintext-bytes", Offset: request.Offset, Length: request.Length}); err != nil {
			return err
		}
		if _, err := output.Write(chunk); err != nil {
			return err
		}
	}
}
