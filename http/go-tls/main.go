// TechEmpower's plaintext and JSON replies with Go's net/http over TLS 1.3. One process serves
// HTTP/1.1 or HTTP/2. Its settings are net/http's own.
package main

import (
	"crypto/tls"
	"encoding/json"
	"log"
	"net/http"
	"os"
)

type message struct {
	Message string `json:"message"`
}

func plaintext(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Server", "Go")
	w.Header().Set("Content-Type", "text/plain")
	w.Write([]byte("Hello, World!"))
}

func jsonReply(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Server", "Go")
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(message{"Hello, World!"})
}

func main() {
	if len(os.Args) != 5 || (os.Args[1] != "h1" && os.Args[1] != "h2") {
		log.Fatal("usage: go-tls h1|h2 ADDRESS CERTIFICATE KEY")
	}
	routes := http.NewServeMux()
	routes.HandleFunc("/plaintext", plaintext)
	routes.HandleFunc("/json", jsonReply)
	server := &http.Server{Addr: os.Args[2], Handler: routes}
	server.TLSConfig = &tls.Config{MinVersion: tls.VersionTLS13}
	if os.Args[1] == "h1" {
		// An empty map keeps net/http from offering HTTP/2.
		server.TLSNextProto = map[string]func(*http.Server, *tls.Conn, http.Handler){}
	}
	log.Fatal(server.ListenAndServeTLS(os.Args[3], os.Args[4]))
}
