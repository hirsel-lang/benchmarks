PORT := 32753
EXTRA_NET := ;UdpSend 127.0.0.1/32 1-65535;UdpBind 127.0.0.1/32 32753-32753
GRANTS := --grant Tasks
PEER := target/peer
LIBS := -lldns
PEER_LIBS := -lldns
include ../resp-kv/compare.mk
