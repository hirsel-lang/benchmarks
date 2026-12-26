#include <chrono>
#include <cstring>
#include <fstream>
#include <thread>
#include <pthread.h>

#define main gap_bfs
#include "upstream/bfs.cc"
#undef main
#define main gap_cc
#include "upstream/cc.cc"
#undef main
#define main gap_pr
#include "upstream/pr_spmv.cc"
#undef main
#define main gap_sssp
#include "upstream/sssp.cc"
#undef main
#define main gap_tc
#include "upstream/tc.cc"
#undef main

using Stamp = chrono::steady_clock;
struct Sample {
  Stamp::time_point begin, end;
  vector<uint32_t> words;
  string summary;
};

Sample query(const Graph &g, const WGraph &wg, const string &name, NodeID source) {
  Sample s;
  s.begin = Stamp::now();
  if (name == "pr") {
    auto scores = PageRankPull(g, 20);
    s.end = Stamp::now();
    double norm = 0;
    for (float f : scores) {
      norm += abs(f);
      uint32_t bits;
      memcpy(&bits, &f, 4);
      s.words.push_back(bits);
    }
    uint64_t bits;
    memcpy(&bits, &norm, 8);
    s.summary = "L1_bits=" + to_string(bits);
  } else if (name == "tc") {
    uint64_t count = OrderedCount(g);
    s.end = Stamp::now();
    s.words = {uint32_t(count), uint32_t(count >> 32)};
    s.summary = "triangles=" + to_string(count);
  } else {
    auto labels = name == "bfs" ? DOBFS(g, source) :
                  name == "cc" ? Afforest(g) : DeltaStep(wg, source, 4);
    s.end = Stamp::now();
    uint64_t sum = 0, hash = 0;
    for (int i = 0; i < g.num_nodes(); ++i) {
      int value = labels[i];
      if (name == "bfs") {
        value = value < 0 ? kDistInf : 0;
        if (!value)
          for (int v = i; v != source; v = labels[v]) ++value;
      }
      s.words.push_back(value);
      if (name == "cc") {
        sum += i == value;
        hash = hash * 1000003 + value;
      } else if (value != kDistInf) sum += value;
    }
    s.summary = name == "cc" ? "count=" + to_string(sum) + " hash=" + to_string(hash)
                             : "sum=" + to_string(sum);
  }
  return s;
}

int main(int argc, char **argv) {
  if (argc != 5) return 1;
  string name = argv[1];
  int width = stoi(argv[2]);
  CLBase cli(argc - 2, argv + 2);
  if (!cli.ParseArgs()) return 1;
  WGraph wg = WeightedBuilder(cli).MakeGraph();
  if (name == "generate") {
    ofstream out("target/peer.graph", ios::binary);
    uint64_t n = wg.num_nodes();
    out.write(reinterpret_cast<char*>(&n), 8);
    for (uint64_t u = 0; u < n; ++u)
      for (WNode v : wg.out_neigh(u)) {
        uint64_t word = (u << 24) | (v.v << 8) | v.w;
        out.write(reinterpret_cast<char*>(&word), 8);
      }
    out.close();
    return !out;
  }
  Graph g = Builder(cli).MakeGraph();
  NodeID source = 0;
  while (!g.out_degree(source)) ++source;
  Sample a, b;
  thread worker;
  pthread_barrier_t ready;
  if (width == 2) {
    if (pthread_barrier_init(&ready, nullptr, 2)) return 3;
    worker = thread([&] {
      pthread_barrier_wait(&ready);
      b = query(g, wg, name, source);
    });
    pthread_barrier_wait(&ready);
  }
  a = query(g, wg, name, source);
  if (width == 2) {
    worker.join();
    pthread_barrier_destroy(&ready);
    if (a.words != b.words) return 2;
    a.begin = min(a.begin, b.begin);
    a.end = max(a.end, b.end);
  }
  ofstream out("target/c.out", ios::binary);
  out.write(reinterpret_cast<char*>(a.words.data()), a.words.size()*4);
  out.close();
  cout << name << ' ' << width << ' ' << a.summary << ' '
       << chrono::duration_cast<chrono::nanoseconds>(a.end-a.begin).count() << endl;
  return !out;
}
