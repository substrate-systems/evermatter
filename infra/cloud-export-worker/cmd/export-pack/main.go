package main

import (
	"context"
	"errors"
	"fmt"
	"net"
	"os"
	"strconv"

	worker "github.com/substrate-systems/evermatter/infra/cloud-export-worker"
)

func run() error {
	if len(os.Args) != 3 {
		return errors.New("export pack needs an inherited socket and a recipient")
	}
	descriptor, err := strconv.ParseUint(os.Args[1], 10, 32)
	if err != nil || descriptor < 3 {
		return errors.New("invalid export pack socket")
	}
	file := os.NewFile(uintptr(descriptor), "pack-control")
	if file == nil {
		return errors.New("missing export pack socket")
	}
	control, err := net.FileConn(file)
	_ = file.Close()
	if err != nil {
		return err
	}
	return worker.RunPackStream(context.Background(), os.Stdin, os.Stdout, control, os.Args[2])
}

func main() {
	if run() != nil {
		fmt.Fprintln(os.Stderr, "protected export pack failed")
		os.Exit(1)
	}
}
