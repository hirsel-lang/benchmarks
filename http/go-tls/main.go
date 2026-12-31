// TechEmpower's plaintext and JSON replies, and /vary/0 to /vary/7, with Go's net/http over TLS 1.3.
// One process serves HTTP/1.1 or HTTP/2, or HTTP/1.1 without TLS. Its settings are net/http's own.
package main

import (
	"crypto/tls"
	"encoding/json"
	"io"
	"log"
	"net/http"
	"os"
	"strconv"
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

type pingResponse struct {
	Message string `json:"message"`
	Status  string `json:"status"`
}

func ping(w http.ResponseWriter, r *http.Request) {
	var input struct {
		Message *string `json:"message"`
	}
	data, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 1024))
	if err != nil {
		w.WriteHeader(http.StatusRequestEntityTooLarge)
		return
	}
	if json.Unmarshal(data, &input) != nil || input.Message == nil {
		w.WriteHeader(http.StatusBadRequest)
		return
	}
	body, err := json.Marshal(pingResponse{*input.Message, "ok"})
	if err != nil {
		w.WriteHeader(http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Write(body)
}

// The values of X-Variant on /vary/0 to /vary/7.
var variants = [...]string{
	"aaaa",
	"bbbbbbbbbbb",
	"ccccccccccccccccccc",
	"dddddddddddddddddddddddddd",
	"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
	"fffffffffffffffffffffffffffffffffffffffff",
	"gggggggggggggggggggggggggggggggggggggggggggggggggggg",
	"hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh",
}

func vary(w http.ResponseWriter, r *http.Request) {
	n, err := strconv.Atoi(r.PathValue("n"))
	if err != nil || n < 0 || n >= len(variants) {
		http.NotFound(w, r)
		return
	}
	w.Header().Set("X-Variant", variants[n])
	plaintext(w, r)
}

func main() {
	if len(os.Args) != 5 || (os.Args[1] != "plain" && os.Args[1] != "h1" && os.Args[1] != "h2") {
		log.Fatal("usage: go-tls plain|h1|h2 ADDRESS CERTIFICATE KEY")
	}
	routes := http.NewServeMux()
	routes.HandleFunc("/plaintext", plaintext)
	routes.HandleFunc("/json", jsonReply)
	routes.HandleFunc("POST /ping", ping)
	routes.HandleFunc("GET /vary/{n}", vary)
	server := &http.Server{Addr: os.Args[2], Handler: routes}
	if os.Args[1] == "plain" {
		log.Fatal(server.ListenAndServe())
	}
	server.TLSConfig = &tls.Config{MinVersion: tls.VersionTLS13}
	if os.Args[1] == "h1" {
		// An empty map keeps net/http from offering HTTP/2.
		server.TLSNextProto = map[string]func(*http.Server, *tls.Conn, http.Handler){}
	}
	log.Fatal(server.ListenAndServeTLS(os.Args[3], os.Args[4]))
}
