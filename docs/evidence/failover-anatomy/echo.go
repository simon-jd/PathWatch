// Stand-in for querygen's HTTPS and gRPC backend in the isolated routing lab.
// Report echoes an acknowledgement. There is no storage or durability test.
package main

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"encoding/pem"
	"io"
	"log"
	"math/big"
	"net"
	"net/http"
	"os"
	"strings"
	"time"

	"google.golang.org/grpc"
	pb "pathwatch.local/pathwatch/proto/pathwatch/v1"
)

type echo struct {
	pb.UnimplementedIngestServer
}

func (echo) Report(_ context.Context, r *pb.ReportRequest) (*pb.ReportResponse, error) {
	return &pb.ReportResponse{
		BatchId: r.BatchId, Status: pb.AckStatus_ACK_STATUS_ACCEPTED,
		CommittedResultCount: uint32(len(r.Results)),
	}, nil
}

func certificate() tls.Certificate {
	pub, key, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		log.Fatal(err)
	}
	spec := &x509.Certificate{
		SerialNumber: big.NewInt(1),
		DNSNames:     []string{"lab.pathwatch.test"},
		NotBefore:    time.Now().Add(-time.Minute),
		NotAfter:     time.Now().Add(24 * time.Hour),
		KeyUsage:     x509.KeyUsageDigitalSignature,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
	}
	der, err := x509.CreateCertificate(rand.Reader, spec, spec, pub, key)
	if err != nil {
		log.Fatal(err)
	}
	if err := os.WriteFile("/run/oppw.crt", pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}), 0644); err != nil {
		log.Fatal(err)
	}
	return tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key}
}

func main() {
	tcp, err := net.Listen("tcp4", ":27211")
	if err != nil {
		log.Fatal(err)
	}
	go func() {
		for {
			c, err := tcp.Accept()
			if err != nil {
				log.Fatal(err)
			}
			go func() {
				defer c.Close()
				_, _ = io.Copy(c, c)
			}()
		}
	}()

	rpc := grpc.NewServer()
	pb.RegisterIngestServer(rpc, echo{})
	mux := http.NewServeMux()
	mux.HandleFunc("GET /v1/measurements/raw", func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.WriteString(w, r.URL.RawQuery)
	})
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		if r.ProtoMajor == 2 && strings.HasPrefix(r.Header.Get("Content-Type"), "application/grpc") {
			rpc.ServeHTTP(w, r)
			return
		}
		http.NotFound(w, r)
	})
	server := &http.Server{
		Addr: ":27210", Handler: mux,
		TLSConfig:         &tls.Config{Certificates: []tls.Certificate{certificate()}, MinVersion: tls.VersionTLS12},
		ReadHeaderTimeout: 5 * time.Second,
	}
	log.Fatal(server.ListenAndServeTLS("", ""))
}
