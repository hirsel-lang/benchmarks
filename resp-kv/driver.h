#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define CHECK(test)                                                                                \
    do {                                                                                           \
        if (!(test)) {                                                                             \
            fprintf(stderr, "%s:%d: %s failed (errno %d)\n", __FILE__, __LINE__, #test, errno);    \
            exit(1);                                                                               \
        }                                                                                          \
    } while (0)
typedef uint64_t ns;
static ns now(void) {
    struct timespec t;
    CHECK(!clock_gettime(CLOCK_MONOTONIC, &t));
    return t.tv_sec * 1000000000ULL + t.tv_nsec;
}
static int compare(const void *a, const void *b) {
    ns x = *(const ns *)a, y = *(const ns *)b;
    return (x > y) - (x < y);
}
static void latency(ns *samples, size_t count) {
    CHECK(count);
    qsort(samples, count, sizeof(ns), compare);
    printf(" p50_us=%.2f p99_us=%.2f", samples[(count * 50 - 1) / 100] / 1e3,
           samples[(count * 99 - 1) / 100] / 1e3);
}
struct counters {
    ns wall, server, load, origin;
};
static ns cpu_time(pid_t p) {
    clockid_t clk;
    struct timespec t;
    CHECK(!clock_getcpuclockid(p, &clk) && !clock_gettime(clk, &t));
    return t.tv_sec * 1000000000ULL + t.tv_nsec;
}
static struct counters snapshot(pid_t server, pid_t origin) {
    return (struct counters){now(), cpu_time(server), cpu_time(0), origin ? cpu_time(origin) : 0};
}
static struct counters delta(struct counters a, struct counters b) {
    return (struct counters){b.wall - a.wall, b.server - a.server, b.load - a.load,
                             b.origin - a.origin};
}
static void utilization(struct counters x) {
    printf(" server_cpu_pct=%.1f load_cpu_pct=%.1f", 100. * x.server / x.wall,
           100. * x.load / x.wall);
    if (x.origin)
        printf(" origin_cpu_pct=%.1f", 100. * x.origin / x.wall);
}
static int server_cpu, upstream_cpu;
static int cpu(const char *arg) {
    char *end;
    long c = strtol(arg, &end, 10);
    cpu_set_t mask;
    CHECK(!sched_getaffinity(0, sizeof mask, &mask));
    CHECK(*arg && !*end && c >= 0 && c < CPU_SETSIZE && !CPU_ISSET(c, &mask));
    return c;
}
static void init(int argc, char **argv) {
    CHECK(argc == 4 && (!strcmp(argv[1], "check") || !strcmp(argv[1], "bench")));
    server_cpu = cpu(argv[2]);
    upstream_cpu = atoi(argv[3]);
    setbuf(stdout, NULL);
    signal(SIGPIPE, SIG_IGN);
    alarm(240);
}
static pid_t start(int core, char **args) {
    pid_t parent = getpid(), p = fork();
    CHECK(p >= 0);
    if (!p) {
        CHECK(!prctl(PR_SET_PDEATHSIG, SIGTERM) && getppid() == parent);
        cpu_set_t mask;
        CPU_ZERO(&mask);
        CPU_SET(core, &mask);
        CHECK(!sched_setaffinity(0, sizeof mask, &mask));
        execvp(args[0], args);
        perror(args[0]);
        _exit(1);
    }
    CHECK(poll(NULL, 0, 150) == 0);
    CHECK(waitpid(p, NULL, WNOHANG) == 0);
    return p;
}
static inline long memory(pid_t p, const char *field) {
    char path[80], line[256];
    snprintf(path, sizeof path, "/proc/%d/status", p);
    FILE *f = fopen(path, "r");
    CHECK(f);
    long kb = 0;
    while (fgets(line, sizeof line, f))
        if (!strncmp(line, field, strlen(field)))
            kb = atol(line + strlen(field));
    fclose(f);
    CHECK(kb > 0);
    return kb;
}
static void stop(pid_t p, const char *name) {
    char cmd[80], comm[80];
    snprintf(cmd, sizeof cmd, "ps -o comm= -p %d", p);
    FILE *f = popen(cmd, "r");
    CHECK(f && fgets(comm, sizeof comm, f) && pclose(f) == 0);
    comm[strcspn(comm, "\n")] = 0;
    CHECK(!strcmp(comm, name));
    int status;
    pid_t done = waitpid(p, &status, WNOHANG);
    if (!done) {
        CHECK(!kill(p, SIGTERM));
        CHECK(waitpid(p, &status, 0) == p);
    } else
        CHECK(done == p);
    CHECK((WIFEXITED(status) && !WEXITSTATUS(status)) ||
          (WIFSIGNALED(status) && WTERMSIG(status) == SIGTERM));
}
static inline int dial(int port, int type) {
    int fd = socket(AF_INET, type | SOCK_CLOEXEC, 0);
    struct sockaddr_in a = {
        .sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    CHECK(fd >= 0 && !connect(fd, (struct sockaddr *)&a, sizeof a));
    struct timeval t = {.tv_sec = 5};
    CHECK(!setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &t, sizeof t));
    CHECK(!setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &t, sizeof t));
    int on = 1;
    if (type == SOCK_STREAM)
        CHECK(!setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on));
    return fd;
}
static inline void send_all(int fd, const void *data, size_t len) {
    const char *s = data;
    while (len) {
        ssize_t n = send(fd, s, len, MSG_NOSIGNAL);
        CHECK(n > 0);
        len -= n;
        s += n;
    }
}
static inline void expect(int fd, const void *data, size_t len) {
    char buf[8192];
    CHECK(len <= sizeof buf && recv(fd, buf, len, MSG_WAITALL) == (ssize_t)len &&
          !memcmp(buf, data, len));
}
#ifdef CLIENTS
static pthread_barrier_t ready, go;
static struct counters parallel(void *(*work)(void *), pid_t server, pid_t origin) {
    pthread_t threads[CLIENTS];
    CHECK(!pthread_barrier_init(&ready, NULL, CLIENTS + 1));
    CHECK(!pthread_barrier_init(&go, NULL, CLIENTS + 1));
    for (long i = 0; i < CLIENTS; i++)
        CHECK(!pthread_create(&threads[i], NULL, work, (void *)i));
    pthread_barrier_wait(&ready);
    struct counters start_time = snapshot(server, origin);
    pthread_barrier_wait(&go);
    for (int i = 0; i < CLIENTS; i++)
        CHECK(!pthread_join(threads[i], NULL));
    struct counters elapsed = delta(start_time, snapshot(server, origin));
    pthread_barrier_destroy(&ready);
    pthread_barrier_destroy(&go);
    return elapsed;
}
#endif
