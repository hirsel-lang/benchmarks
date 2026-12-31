// Instantiated twice by peer.c, once per scalar width.
static Sample FN(integrate)(size_t n, bool one, bool layout) {
    REAL *p[6];
    for (size_t j = 0; j < 6; ++j) p[j] = reserve(n, sizeof(REAL));
    for (size_t i = 0; i < n; ++i) {
        p[0][i] = p[1][i] = p[2][i] = 0;
        p[3][i] = layout ? 1 + i % 4 : 1;
        p[4][i] = layout ? 2 : 1;
        p[5][i] = layout ? 3 : 1;
    }
    uint64_t start = 0, work = 0;
    for (size_t t = 0; t < WARM + FRAMES; ++t) {
        if (t == WARM) { start = now(); work = 0; }
        for (size_t i = 0; i < n; ++i) {
            p[0][i] += p[3][i];
            ++work;
            if (!one) {
                p[1][i] += p[4][i];
                p[2][i] += p[5][i];
                work += 2;
            }
        }
    }
    uint64_t ns = now() - start;
    int64_t sum = 0;
    for (size_t c = 0; c < 3; ++c) {
        for (size_t i = 0; i < n; ++i) {
            assert(p[c][i] == (one && c > 0 ? 0 : (WARM + FRAMES) * p[c + 3][i]));
            sum += (int64_t)p[c][i];
        }
    }
    for (size_t j = 0; j < 6; ++j) free(p[j]);
    return (Sample){sum, work, ns};
}

static Sample FN(insert)(void) {
    REAL *worlds[6][25];
    REAL seed[25] = {0};
    seed[0] = seed[5] = seed[10] = seed[15] = 1;
    seed[16] = seed[19] = seed[22] = 1;
    for (size_t w = 0; w < 6; ++w)
        for (size_t c = 0; c < 25; ++c) worlds[w][c] = reserve(N, sizeof(REAL));
    uint64_t ns = 0, work = 0;
    for (size_t w = 0; w < 6; ++w) {
        size_t used = 0;
        uint64_t start = now();
        for (size_t i = 0; i < N; ++i) {
            for (size_t c = 0; c < 25; ++c) worlds[w][c][used] = seed[c];
            ++used;
        }
        uint64_t elapsed = now() - start;
        if (w) { ns += elapsed; work += used; }
    }
    int64_t sum = 0;
    for (size_t w = 0; w < 6; ++w) {
        for (size_t c = 0; c < 25; ++c) {
            for (size_t i = 0; i < N; ++i) {
                assert(worlds[w][c][i] == seed[c]);
                sum += (int64_t)worlds[w][c][i];
            }
            free(worlds[w][c]);
        }
    }
    return (Sample){sum, work, ns};
}

static Sample FN(fragments)(bool twice) {
    REAL *p[26];
    for (size_t j = 0; j < 26; ++j) {
        p[j] = reserve(20, sizeof(REAL));
        for (size_t i = 0; i < 20; ++i) p[j][i] = 1;
        for (size_t t = 0; t < WARM; ++t)
            for (size_t i = 0; i < 20; ++i)
                p[j][i] = twice ? p[j][i] * 2 : p[j][i] + 1;
    }
    uint64_t ns = 0, work = 0;
    for (size_t j = 0; j < 26; ++j) {
        uint64_t start = now();
        for (size_t t = 0; t < 900; ++t) {
            for (size_t i = 0; i < 20; ++i) {
                p[j][i] = twice ? p[j][i] * 2 : p[j][i] + 1;
                ++work;
            }
        }
        ns += now() - start;
    }
    int64_t sum = 0;
    for (size_t j = 0; j < 26; ++j) {
        for (size_t i = 0; i < 20; ++i) {
            REAL value = p[j][i];
            if (twice)
                for (size_t t = 0; t < 1000; ++t) value *= (REAL)0.5;
            assert(value == (twice ? 1 : 1001));
            sum += (int64_t)value;
        }
        free(p[j]);
    }
    return (Sample){sum, work, ns};
}

static Sample FN(presence)(void) {
    INT flags[N] = {0}, counts[N] = {0};
    uint64_t start = 0, work = 0;
    for (size_t t = 0; t < WARM + FRAMES; ++t) {
        if (t == WARM) { start = now(); work = 0; }
        for (size_t i = 0; i < N; ++i) {
            flags[i] += counts[i] + 1;
            ++work;
        }
        for (size_t i = 0; i < N; ++i) {
            counts[i] = flags[i];
            flags[i] = 0;
            ++work;
        }
    }
    uint64_t ns = now() - start;
    int64_t sum = 0;
    for (size_t i = 0; i < N; ++i) {
        assert(flags[i] == 0 && counts[i] == WARM + FRAMES);
        sum += (counts[i] == WARM + FRAMES) + (flags[i] == 0);
    }
    return (Sample){sum, work, ns};
}

// Invert the matrix in each row using twelve 2x2 minors and one determinant.
// Keep a rotating trace since final state repeats after every two inversions.
static Sample FN(heavy)(void) {
    const REAL seed[16] = {-3,-3,2,-3, 2,-3,-1,-3, -1,-1,2,2, 1,2,-3,-3};
    REAL *m[33];
    for (size_t col = 0; col < 33; ++col) {
        m[col] = reserve(1000, sizeof(REAL));
        for (size_t row = 0; row < 1000; ++row)
            m[col][row] = col < 16 ? seed[col] : 0;
    }
    uint64_t start = 0, work = 0;
    REAL trace = 0;
    for (size_t pass = 0; pass < 1300; ++pass) {
        if (pass == 300) {
            assert(trace == 375);
            trace = 0;
            work = 0;
            start = now();
        }
        for (size_t row = 0; row < 1000; ++row) {
            REAL a=m[0][row], b=m[1][row], c=m[2][row], d=m[3][row];
            REAL e=m[4][row], f=m[5][row], g=m[6][row], h=m[7][row];
            REAL i=m[8][row], j=m[9][row], k=m[10][row], l=m[11][row];
            REAL p=m[12][row], q=m[13][row], r=m[14][row], s=m[15][row];
            REAL u0=a*f-b*e, u1=a*g-c*e, u2=a*h-d*e;
            REAL u3=b*g-c*f, u4=b*h-d*f, u5=c*h-d*g;
            REAL v0=i*q-j*p, v1=i*r-k*p, v2=i*s-l*p;
            REAL v3=j*r-k*q, v4=j*s-l*q, v5=k*s-l*r;
            REAL det = u0*v5 - u1*v4 + u2*v3 + u3*v2 - u4*v1 + u5*v0;
            m[32][row] = det;
            m[16][row] = (f*v5 - g*v4 + h*v3) / det;
            m[17][row] = (c*v4 - b*v5 - d*v3) / det;
            m[18][row] = (q*u5 - r*u4 + s*u3) / det;
            m[19][row] = (k*u4 - j*u5 - l*u3) / det;
            m[20][row] = (g*v2 - e*v5 - h*v1) / det;
            m[21][row] = (a*v5 - c*v2 + d*v1) / det;
            m[22][row] = (r*u2 - p*u5 - s*u1) / det;
            m[23][row] = (i*u5 - k*u2 + l*u1) / det;
            m[24][row] = (e*v4 - f*v2 + h*v0) / det;
            m[25][row] = (b*v2 - a*v4 - d*v0) / det;
            m[26][row] = (p*u4 - q*u2 + s*u0) / det;
            m[27][row] = (j*u2 - i*u4 - l*u0) / det;
            m[28][row] = (f*v1 - e*v3 - g*v0) / det;
            m[29][row] = (a*v3 - b*v1 + c*v0) / det;
            m[30][row] = (q*u1 - p*u3 - r*u0) / det;
            m[31][row] = (i*u3 - j*u1 + k*u0) / det;
            for (size_t col = 0; col < 16; ++col)
                m[col][row] = m[16 + col][row];
            ++work;
        }
        trace += m[32][pass < 300 ? pass : pass - 300];
    }
    uint64_t ns = now() - start;
    assert(trace == 1250);
    REAL sum = 0;
    for (size_t row = 0; row < 1000; ++row) {
        for (size_t c = 0; c < 32; ++c) {
            assert(m[c][row] == seed[c % 16]);
            sum += m[c][row];
        }
        assert(m[32][row] == (REAL)0.5);
        sum += m[32][row];
    }
    assert((REAL)(int64_t)sum == sum);
    for (size_t c = 0; c < 33; ++c) free(m[c]);
    return (Sample){(int64_t)sum, work, ns};
}
