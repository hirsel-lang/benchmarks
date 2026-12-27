#include <elf.h>
#include <linux/perf_event.h>
#include <linux/hw_breakpoint.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>

typedef struct {
    int instructions, cycles, probes[4], n;
    bool self;
    clockid_t clock;
    uint64_t cpu, ins, ticks, alloc;
} Meter;

static uint64_t now(clockid_t id) {
    struct timespec t;
    CHECK(!clock_gettime(id, &t));
    return t.tv_sec * UINT64_C(1000000000) + t.tv_nsec;
}

static int counter(pid_t pid, struct perf_event_attr a) {
    a.size = sizeof(a);
    a.disabled = a.exclude_kernel = a.exclude_hv = 1;
    a.read_format = PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING;
    int fd = syscall(SYS_perf_event_open, &a, pid, -1, -1, PERF_FLAG_FD_CLOEXEC);
    CHECK(fd >= 0);
    return fd;
}

// Count allocation entries in this runner’s own pinned Direct child. Resolve PIE once at READY.
static void direct_probes(Meter *m, int pid, const char *path) {
    const char *names[] = {"hirsel_core_alloc", "hirsel_core_alloc_admitted",
                           "hirsel_core_region_alloc", "hirsel_core_region_slot_alloc"};
    int fd = open(path, O_RDONLY);
    struct stat st;
    CHECK(fd >= 0 && !fstat(fd, &st));
    char *elf = mmap(NULL, st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    CHECK(elf != MAP_FAILED);
    Elf64_Ehdr *h = (void *)elf;
    CHECK(!memcmp(h->e_ident, ELFMAG, 4) && h->e_ident[EI_CLASS] == ELFCLASS64);
    Elf64_Shdr *sections = (void *)(elf + h->e_shoff);
    char maps[64], line[1024];
    snprintf(maps, sizeof(maps), "/proc/%d/maps", pid);
    FILE *f = fopen(maps, "r");
    unsigned long base = 0, offset = 0, inode = 0;
    CHECK(f);
    while (fgets(line, sizeof(line), f)) {
        if (sscanf(line, "%lx-%*x %*s %lx %*s %lu", &base, &offset, &inode) == 3 &&
            inode == st.st_ino && !offset)
            break;
    }
    CHECK(inode == st.st_ino && !offset && base && h->e_type == ET_DYN);
    fclose(f);
    // An image that uses no region links none of the region entries.
    bool regions = false;
    for (unsigned i = 0; i < h->e_shnum; ++i) {
        Elf64_Shdr *s = &sections[i];
        if (s->sh_type != SHT_SYMTAB)
            continue;
        char *strings = elf + sections[s->sh_link].sh_offset;
        Elf64_Sym *syms = (void *)(elf + s->sh_offset);
        for (size_t j = 0; j < s->sh_size / sizeof(*syms); ++j) {
            Elf64_Sym sym = syms[j];
            if (ELF64_ST_TYPE(sym.st_info) != STT_FUNC || sym.st_shndx >= h->e_shnum)
                continue;
            regions |= !strncmp(strings + sym.st_name, "hirsel_core_region_", 19);
            for (size_t k = 0; k < sizeof(names) / sizeof(*names); ++k) {
                if (strcmp(strings + sym.st_name, names[k]))
                    continue;

                CHECK(m->n < 4);
                m->probes[m->n++] =
                    counter(pid, (struct perf_event_attr){.type = PERF_TYPE_BREAKPOINT,
                                                          .bp_type = HW_BREAKPOINT_X,
                                                          .bp_addr = base + sym.st_value,
                                                          .bp_len = HW_BREAKPOINT_LEN_8});
            }
        }
    }
    CHECK(m->n == (regions ? 4 : 2));
    munmap(elf, st.st_size);
    close(fd);
}

static Meter meter(pid_t pid, const char *image, bool allocations) {
    Meter m = {.self = !pid};
    CHECK(!clock_getcpuclockid(pid, &m.clock));
    m.instructions = counter(pid, (struct perf_event_attr){.type = PERF_TYPE_HARDWARE,
                                                           .config = PERF_COUNT_HW_INSTRUCTIONS});
    m.cycles = counter(pid, (struct perf_event_attr){.type = PERF_TYPE_HARDWARE,
                                                     .config = PERF_COUNT_HW_CPU_CYCLES});
    if (allocations && image)
        direct_probes(&m, pid, image);
    return m;
}

static void sample_counter(int fd, uint64_t data[3]) {
    CHECK(read(fd, data, 24) == 24);
}

// The kernel charges a process its CPU time when it leaves the CPU or at a tick, so the clock of
// another process still running reads low, down to no time at all. Its counters' enabled time is
// exact and stands still once it has left. The caller's own clock is always exact.
static uint64_t clock_of(const Meter *m) {
    uint64_t data[3] = {0}, last = 1;
    for (int i = 0; !m->self && data[1] != last; i++) {
        CHECK(i < 1000000);
        last = data[1];
        sample_counter(m->instructions, data);
    }
    return now(m->clock);
}

static void enable(Meter *m) {
    for (int i = 0; i < m->n; i++)
        CHECK(!ioctl(m->probes[i], PERF_EVENT_IOC_ENABLE, 0));
    CHECK(!ioctl(m->instructions, PERF_EVENT_IOC_ENABLE, 0));
    CHECK(!ioctl(m->cycles, PERF_EVENT_IOC_ENABLE, 0));
    m->cpu = clock_of(m);
}

static uint64_t finish_counter(int fd) {
    uint64_t data[3];
    CHECK(!ioctl(fd, PERF_EVENT_IOC_DISABLE, 0));
    sample_counter(fd, data);
    CHECK(data[1] > 0 && data[2] == data[1]);
    close(fd);
    return data[0];
}

static void disable(Meter *m) {
    m->cpu = clock_of(m) - m->cpu;
    m->ins = finish_counter(m->instructions);
    m->ticks = finish_counter(m->cycles);
    CHECK(m->ins && m->ticks && m->cpu);
    for (int i = 0; i < m->n; i++)
        m->alloc += finish_counter(m->probes[i]);
}

static void pin(int core) {
    cpu_set_t set;
    CPU_ZERO(&set);
    CHECK(core >= 0 && core < CPU_SETSIZE);
    CPU_SET(core, &set);
    CHECK(!sched_setaffinity(0, sizeof(set), &set));
}
