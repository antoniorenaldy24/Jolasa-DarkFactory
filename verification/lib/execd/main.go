package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"os/exec"
	"strings"
	"time"
	"unicode"
)

type execReq struct {
	Args    []string `json:"args"`
	Stdin   string   `json:"stdin"`
	Timeout int      `json:"timeout"`
}

type execResp struct {
	Exit   int    `json:"exit"`
	Stdout string `json:"stdout"`
	Stderr string `json:"stderr"`
}

func loadTarget() []string {
	raw := strings.TrimSpace(os.Getenv("DF_CLI_TARGET"))
	if raw == "" {
		return nil
	}
	var arr []string
	if err := json.Unmarshal([]byte(raw), &arr); err == nil && len(arr) > 0 {
		return arr
	}
	return strings.Fields(raw)
}

func runTarget(target, args []string, stdin string, timeoutSec int) (int, string, string) {
	if len(target) == 0 {
		return 127, "", "DF_CLI_TARGET is empty"
	}
	if timeoutSec <= 0 {
		timeoutSec = 20
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(timeoutSec)*time.Second)
	defer cancel()

	fullArgs := append([]string{}, target[1:]...)
	fullArgs = append(fullArgs, args...)
	cmd := exec.CommandContext(ctx, target[0], fullArgs...)
	if stdin != "" {
		cmd.Stdin = strings.NewReader(stdin)
	}
	var outBuf, errBuf bytes.Buffer
	cmd.Stdout = &outBuf
	cmd.Stderr = &errBuf

	err := cmd.Run()
	code := 0
	if err != nil {
		if errors.Is(ctx.Err(), context.DeadlineExceeded) {
			code = 124
		} else if ee, ok := err.(*exec.ExitError); ok {
			code = ee.ExitCode()
		} else {
			code = 127
			errBuf.WriteString(err.Error())
		}
	}
	return code, outBuf.String(), errBuf.String()
}

func mutateCLI(mode string, code int, stdout string) (int, string, bool) {
	switch mode {
	case "M1":
		if code == 0 {
			return 1, stdout, true
		}
		return 0, stdout, true
	case "M2":
		lines := strings.Split(stdout, "\n")
		for i, line := range lines {
			if strings.TrimSpace(line) == "" {
				continue
			}
			runes := []rune(line)
			for j, r := range runes {
				if unicode.IsDigit(r) {
					if r == '9' {
						runes[j] = '0'
					} else {
						runes[j] = r + 1
					}
					lines[i] = string(runes)
					return code, strings.Join(lines, "\n"), true
				}
			}
			for j, r := range runes {
				if unicode.IsLetter(r) {
					if r == 'z' {
						runes[j] = 'a'
					} else if r == 'Z' {
						runes[j] = 'A'
					} else {
						runes[j] = r + 1
					}
					lines[i] = string(runes)
					return code, strings.Join(lines, "\n"), true
				}
			}
			return code, stdout, false
		}
		return code, stdout, false
	case "M3":
		hasTrailing := strings.HasSuffix(stdout, "\n")
		trimmed := strings.TrimSuffix(stdout, "\n")
		if trimmed == "" {
			return code, stdout, false
		}
		lines := strings.Split(trimmed, "\n")
		if len(lines) == 0 {
			return code, stdout, false
		}
		kept := lines[:len(lines)-1]
		res := strings.Join(kept, "\n")
		if hasTrailing && res != "" {
			res += "\n"
		}
		return code, res, true
	default:
		return code, stdout, false
	}
}

func main() {
	target := loadTarget()
	if len(os.Args) >= 2 && os.Args[1] == "--health" {
		code, stdout, stderr := runTarget(target, os.Args[2:], "", 15)
		os.Stdout.WriteString(stdout)
		os.Stderr.WriteString(stderr)
		os.Exit(code)
	}

	mode := strings.TrimSpace(os.Getenv("DF_MUTANT_MODE"))
	port := strings.TrimSpace(os.Getenv("PORT"))
	if port == "" {
		port = "8080"
	}

	mux := http.NewServeMux()
	mux.HandleFunc("/__df_ping", func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
		w.Write([]byte("ok"))
	})
	mux.HandleFunc("/__df_exec", func(w http.ResponseWriter, r *http.Request) {
		var req execReq
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "bad request", http.StatusBadRequest)
			return
		}
		code, stdout, stderr := runTarget(target, req.Args, req.Stdin, req.Timeout)
		applied := false
		if mode == "M1" || mode == "M2" || mode == "M3" {
			code, stdout, applied = mutateCLI(mode, code, stdout)
		}
		if applied {
			w.Header().Set("X-DF-Mutant-Applied", "1")
		} else {
			w.Header().Set("X-DF-Mutant-Applied", "0")
		}
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(execResp{Exit: code, Stdout: stdout, Stderr: stderr})
	})

	srv := &http.Server{Addr: ":" + port, Handler: mux}
	if err := srv.ListenAndServe(); err != nil {
		os.Exit(1)
	}
}
