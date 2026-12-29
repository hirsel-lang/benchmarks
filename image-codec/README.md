# Lossless image codecs and half-size bilinear resize

Run `make check CPU=25` on x86-64 Linux with SSSE3, GNU Make, Bash, taskset, coreutils, a C compiler, libpng development files and Hirsel. Set `HIRSEL` to the compiler path if needed. The first build resolves the locked [pure Hirsel image_core package](https://github.com/hirsel-lang/codecs/tree/50375108a112dc797870f0265813efdcdd1543f1/image_core). Subsequent runs use `make measure` and need no image downloads. The C program builds with `-O3 -march=native` and links the system libpng. [qoi.h](qoi.h) is the upstream [MIT reference](https://github.com/phoboslab/qoi/tree/ffb2d2cb74a1de60819b21b939f7209aa53e91c1).

## Work and parity

The peer generates four 1920 × 1080 RGBA8 frames locally. They cover a smooth color ramp, flat tiled UI with translucent borders, xorshift32 RGB noise, and a shaded gradient with grain and variable alpha. These synthetic frames total 8,294,400 pixels. They are independent of any photo dataset.

Both sides encode the original pixels. Both decode the same C-produced streams and compare dimensions and every RGBA byte with the original. Hirsel also compares its encoded QOI bytes directly with the reference. PNG uses Hirsel level 6 with the Paeth filter and libpng's default compression. The filters and DEFLATE choices can differ. The C verifier reads each Hirsel PNG with libpng and compares it with a freshly generated frame. The decoded PNG goes through a 2× downscale to 960 × 540. At this scale the four bilinear weights at each output pixel center are exactly ¼. Both implementations round each straight RGBA channel with `(sum + 2) >> 2`.

The resize outputs must match byte for byte. [Twelve pinned SHA-256 digests](expected.sha256) cover the four common RGBA buffers, four QOI streams and four reduced buffers. The measured QOI corpus totals 13,149,608 bytes. The PNG totals were 8,918,912 bytes for Hirsel and 9,252,785 for libpng. The laws cover CRC rejection and compare the SIMD and remaining scalar pixels against independent sums.

## CPU 25 results

Medians of [three paired runs](samples.txt) on a shared Intel Core i9-13900, Linux x86-64, GCC 15.2, libpng 1.6.57 and Hirsel release compiler `2a3f174d6bf33b96a2ee733429ddafd13c84a020f83772cd1b199ce1eb3287e1`. Each pair runs C then Hirsel. Monotonic elapsed times sum each stage over the four frames, excluding generation, file I/O and checks. Rates use input pixels, including for resize. The host had variable load. The small resize difference is within the observed variation.

| Stage | Hirsel ms | MPix/s | C ms | MPix/s |
|---|---:|---:|---:|---:|
| QOI encode | 134.106 | 61.85 | 61.077 | 135.80 |
| QOI decode | 87.720 | 94.56 | 57.965 | 143.09 |
| PNG encode | 1021.461 | 8.12 | 1411.019 | 5.88 |
| PNG decode | 207.547 | 39.96 | 135.044 | 61.42 |
| Bilinear resize | 8.459 | 980.58 | 8.287 | 1000.90 |

## Code generation

An initial vector helper cost two calls per four output pixels. Disassembly showed repeated constant construction, stack and task-budget checks and transfers between scalar and vector registers. Moving the work into the loop removed those calls. In the measured binary, `objdump -d target/hirsel` shows native `pshufb`, `pmaddubsw` and `packuswb`. Each of the four swizzles still rebuilds a mask with shifts, packing and saturated addition and tests a feature flag inside the loop (first at offset `0x1b9197`). GCC reuses a single mask register for the equivalent SSSE3 intrinsics. No individual compiler cause was isolated for the codec timing differences.
