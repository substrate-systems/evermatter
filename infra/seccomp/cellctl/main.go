//go:build linux

// Command cellctl writes the seccomp profile for cellctl's own Pod.
//
// The profile is containerd's default profile, read from the containerd release that
// ships in the pinned K3s, minus the syscall families named below. It is a static file:
// unlike the RuntimeDefault profile, it never gains a syscall that a later containerd
// adds. The operator installs it on each node (the k3s role, tag cellctl_seccomp) and
// switches it on with cellctl.seccompProfile=Localhost.
//
// Run it from this directory:
//
//	GOARCH=amd64 go run .
//
// CI regenerates the file and fails when the committed copy differs.
package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"

	"github.com/containerd/containerd/v2/contrib/seccomp"
	"github.com/opencontainers/runtime-spec/specs-go"
	"golang.org/x/sys/unix"
)

// The K3s release whose containerd go.mod pins. tests/test_hosted_ansible_contract.py fails
// when K3S_VERSION in infra/tool-versions.env differs from it.
const k3sRelease = "v1.35.6+k3s1"

// Each group is one reason, and the names a reason removes. A name that upstream no
// longer lists stops the run, so a rename in a later containerd is noticed.
var removals = []struct {
	reason string
	names  []string
}{
	{"pipe-buffer page splicing: the calls behind the Dirty Pipe class of kernel bugs",
		[]string{"splice", "vmsplice", "tee"}},
	{"System V message queues: kernel surface that cellctl never uses",
		[]string{"msgget", "msgsnd", "msgrcv", "msgctl"}},
	{"extended attribute writes: cellctl sets no attribute on any file",
		[]string{"setxattr", "lsetxattr", "fsetxattr", "setxattrat",
			"removexattr", "lremovexattr", "fremovexattr", "removexattrat"}},
	{"fileless execution: memfd_create plus execveat runs code from an anonymous file; /tmp still allows exec, so this closes one route, not all",
		[]string{"memfd_create", "execveat"}},
	{"modify_ldt: installs a segment descriptor; cellctl is 64-bit Python and never needs one",
		[]string{"modify_ldt"}},
}

// The kernel adds this rule to upstream's output only on kernel 4.8 and later, so its
// absence is not an error: cellctl never inspects or traces another process.
var tracing = []string{"ptrace", "process_vm_readv", "process_vm_writev"}

// Every socket family cellctl opens, with no condition on the protocol.
var socketFamilies = []uint64{unix.AF_UNIX, unix.AF_INET, unix.AF_INET6}

func main() {
	out := flag.String("out", "../../helm/platform/files/seccomp/cellctl.json", "file to write")
	flag.Parse()
	// The upstream rules and the architecture list follow runtime.GOARCH, and the profile
	// ships for amd64 nodes only.
	if runtime.GOARCH != "amd64" {
		fail("run with GOARCH=amd64, not %s", runtime.GOARCH)
	}

	// cellctl's container drops ALL, so its capability sets are empty and upstream adds no
	// rule that a capability unlocks.
	spec := &specs.Spec{Process: &specs.Process{Capabilities: &specs.LinuxCapabilities{}}}
	profile := seccomp.DefaultProfile(spec)

	// amd64 only: int 0x80 and x32 calls fall to the default action instead of an allow rule.
	profile.Architectures = []specs.Arch{specs.ArchX86_64}

	for _, group := range removals {
		if missing := removeNames(profile, group.names); len(missing) > 0 {
			fail("upstream no longer lists %s (%s)", strings.Join(missing, ", "), group.reason)
		}
	}
	removeNames(profile, tracing)

	// Upstream allows every socket family except AF_ALG and AF_VSOCK, by three range rules.
	// One allow per family closes AF_ALG, AF_PACKET, AF_VSOCK and the rest. Netlink gets only
	// the route protocol, the one glibc's getaddrinfo opens; libseccomp ANDs the two args.
	before := len(profile.Syscalls)
	profile.Syscalls = slices.DeleteFunc(profile.Syscalls, func(rule specs.LinuxSyscall) bool {
		return slices.Equal(rule.Names, []string{"socket"}) && len(rule.Args) == 1
	})
	if before-len(profile.Syscalls) != 3 {
		fail("upstream's socket family rules changed: removed %d rules, expected 3", before-len(profile.Syscalls))
	}
	for _, family := range socketFamilies {
		profile.Syscalls = append(profile.Syscalls, specs.LinuxSyscall{
			Names:  []string{"socket"},
			Action: specs.ActAllow,
			Args:   []specs.LinuxSeccompArg{{Index: 0, Value: family, Op: specs.OpEqualTo}},
		})
	}
	profile.Syscalls = append(profile.Syscalls, specs.LinuxSyscall{
		Names:  []string{"socket"},
		Action: specs.ActAllow,
		Args: []specs.LinuxSeccompArg{
			{Index: 0, Value: unix.AF_NETLINK, Op: specs.OpEqualTo},
			{Index: 2, Value: unix.NETLINK_ROUTE, Op: specs.OpEqualTo},
		},
	})

	// socketpair runs a family's create code too, and upstream allows it for every family.
	// cellctl needs it only for unix pairs, such as asyncio's self-pipe.
	if missing := removeNames(profile, []string{"socketpair"}); len(missing) > 0 {
		fail("upstream no longer allows socketpair unconditionally")
	}
	profile.Syscalls = append(profile.Syscalls, specs.LinuxSyscall{
		Names:  []string{"socketpair"},
		Action: specs.ActAllow,
		Args:   []specs.LinuxSeccompArg{{Index: 0, Value: unix.AF_UNIX, Op: specs.OpEqualTo}},
	})

	// No SECCOMP_FILTER_FLAG_LOG and no log action: a caller could flood the node's audit
	// stream with denied calls.
	data, err := json.MarshalIndent(profile, "", "  ")
	if err != nil {
		fail("%v", err)
	}
	data = append(bytes.TrimRight(data, "\n"), '\n')
	if err := os.MkdirAll(filepath.Dir(*out), 0o755); err != nil {
		fail("%v", err)
	}
	if err := os.WriteFile(*out, data, 0o644); err != nil {
		fail("%v", err)
	}
}

// removeNames deletes the names from every rule, drops a rule left with none, and
// returns the names that no rule listed.
func removeNames(profile *specs.LinuxSeccomp, names []string) []string {
	found := map[string]bool{}
	rules := profile.Syscalls[:0]
	for _, rule := range profile.Syscalls {
		rule.Names = slices.DeleteFunc(slices.Clone(rule.Names), func(name string) bool {
			if slices.Contains(names, name) {
				found[name] = true
				return true
			}
			return false
		})
		if len(rule.Names) > 0 {
			rules = append(rules, rule)
		}
	}
	profile.Syscalls = rules
	var missing []string
	for _, name := range names {
		if !found[name] {
			missing = append(missing, name)
		}
	}
	return missing
}

func fail(format string, args ...any) {
	fmt.Fprintf(os.Stderr, "seccomp/cellctl: "+format+"\n", args...)
	os.Exit(1)
}
