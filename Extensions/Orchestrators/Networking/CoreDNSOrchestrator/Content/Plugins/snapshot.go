package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"regexp"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/redis/go-redis/v9"
	"github.com/redis/go-redis/v9/logging"
)

const (
	snapshotPath = "/run/snapshot/zone.json"
	maxSnapshot  = 2 << 20
	caPath       = "/run/secrets/redis-ca.pem"
)

var (
	identifier    = regexp.MustCompile("^[A-Za-z0-9_-]{1,48}$")
	errSnapshot   = errors.New("invalid or absent zone snapshot")
	errRevision   = errors.New("stale or conflicting snapshot revision")
	errConnection = errors.New("Redis transaction failed, check endpoint, TLS and credentials")
)

func connection(endpoint, username string) (*redis.Client, error) {
	password := os.Getenv("CELESTIA_DNS_REDIS_PASSWORD")
	if password == "" || !identifier.MatchString(username) {
		return nil, errors.New("missing snapshot credentials")
	}
	if username == "-" {
		username = ""
	}
	address, secure := strings.CutPrefix(endpoint, "tls://")
	host, port, err := net.SplitHostPort(address)
	n, portErr := strconv.ParseUint(port, 10, 16)
	if err != nil || host == "" || portErr != nil || n < 1 || strings.ContainsAny(host, "/@?# \n\t") {
		return nil, errors.New("invalid Redis endpoint")
	}
	opts := &redis.Options{
		Addr: address, Username: username, Password: password, DisableIdentity: true,
		DialTimeout: 3 * time.Second, ReadTimeout: 3 * time.Second, WriteTimeout: 3 * time.Second,
		ContextTimeoutEnabled: true, MaxRetries: -1, PoolSize: 1,
	}
	if secure {
		cfg := &tls.Config{ServerName: host, MinVersion: tls.VersionTLS12}
		if pem, err := os.ReadFile(caPath); err == nil {
			cfg.RootCAs = x509.NewCertPool()
			if !cfg.RootCAs.AppendCertsFromPEM(pem) {
				return nil, errors.New("invalid Redis root CA")
			}
		} else if !os.IsNotExist(err) {
			return nil, err
		}
		opts.TLSConfig = cfg
	} else if !net.ParseIP(host).IsLoopback() {
		return nil, errors.New("remote Redis requires tls://")
	}
	// A snapshot receipt is the only output on success.
	redis.SetLogger(&logging.VoidLogger{})
	return redis.NewClient(opts), nil
}

func validPayload(data []byte) bool {
	return len(data) <= maxSnapshot && bytes.HasPrefix(bytes.TrimSpace(data), []byte("{")) && json.Valid(data)
}

// A single HMGET reads a consistent pair even during concurrent publication.
func read(ctx context.Context, db redis.Cmdable, key string) (uint64, string, error) {
	pair, err := db.HMGet(ctx, key, "revision", "payload").Result()
	if err != nil {
		return 0, "", errConnection
	}
	if pair[0] == nil && pair[1] == nil {
		return 0, "", nil
	}
	version, _ := pair[0].(string)
	payload, _ := pair[1].(string)
	n, err := strconv.ParseUint(version, 10, 31)
	if err != nil || n == 0 || !validPayload([]byte(payload)) {
		return 0, "", errSnapshot
	}
	return n, payload, nil
}

// WATCH rejects stale writers at EXEC. Retry comparisons using the new revision.
func publish(ctx context.Context, db *redis.Client, key string, revision uint64) (string, error) {
	file, err := os.OpenFile(snapshotPath, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return "", err
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() {
		return "", errSnapshot
	}
	data, err := io.ReadAll(io.LimitReader(file, maxSnapshot+1))
	if err != nil || !validPayload(data) {
		return "", errSnapshot
	}
	for attempt := 0; attempt < 5; attempt++ {
		status := "published"
		err = db.Watch(ctx, func(tx *redis.Tx) error {
			old, prior, err := read(ctx, tx, key)
			if err != nil {
				return err
			}
			if old > revision || old == revision && prior != string(data) {
				return errRevision
			}
			if old == revision {
				status = "unchanged"
				return nil
			}
			_, err = tx.TxPipelined(ctx, func(p redis.Pipeliner) error {
				p.HSet(ctx, key, "revision", revision, "payload", data)
				return nil
			})
			return err
		}, key)
		if err == nil {
			return status, nil
		}
		if errors.Is(err, errSnapshot) || errors.Is(err, errRevision) {
			return "", err
		}
		if !errors.Is(err, redis.TxFailedErr) {
			return "", errConnection
		}
	}
	return "", errRevision
}

// Write into a per-call staging directory. Celestia validates zone ownership and
// record types before separately activating the downloaded specification.
func receive(payload string) error {
	file, err := os.CreateTemp("/run/snapshot", ".incoming-")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	if _, err = file.WriteString(payload); err == nil {
		err = file.Sync()
	}
	closeErr := file.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	return os.Rename(file.Name(), snapshotPath)
}

func snapshot(args []string) error {
	if len(args) != 5 || (args[0] != "push" && args[0] != "pull") || !identifier.MatchString(args[3]) {
		return errors.New("expected snapshot push|pull [tls://]host:port user|- namespace revision")
	}
	revision, err := strconv.ParseUint(args[4], 10, 31)
	if err != nil || (args[0] == "push" && revision == 0) {
		return errRevision
	}
	db, err := connection(args[1], args[2])
	if err != nil {
		return err
	}
	defer db.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	key := "nova:snapshot:" + args[3]
	status := "received"
	if args[0] == "push" {
		status, err = publish(ctx, db, key, revision)
		if err != nil {
			return err
		}
	} else {
		n, payload, err := read(ctx, db, key)
		if err != nil {
			return err
		}
		if n == 0 {
			return errSnapshot
		}
		if n < revision {
			return errRevision
		}
		if err = receive(payload); err != nil {
			return err
		}
		revision = n
	}
	_, err = fmt.Printf("{\"status\":\"%s\",\"revision\":%d}\n", status, revision)
	return err
}
