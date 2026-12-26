#include <png.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#define QOI_NO_STDIO
#define QOI_IMPLEMENTATION
#include "qoi.h"

enum { W = 1920, H = 1080, BYTES = W * H * 4 };
static uint64_t now(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return t.tv_sec * 1000000000ULL + t.tv_nsec;
}
#define CHECK(x)                                                               \
  do {                                                                         \
    if (!(x)) {                                                                \
      fprintf(stderr, "failed %s at %d\n", #x, __LINE__);                      \
      exit(1);                                                                 \
    }                                                                          \
  } while (0)
static void save(int frame, const char *suffix, const void *buf, size_t len) {
  char name[64];
  snprintf(name, sizeof name, "%d.%s", frame, suffix);
  FILE *f = fopen(name, "wb");
  CHECK(f && fwrite(buf, 1, len, f) == len && fclose(f) == 0);
}
static uint8_t *fixture(int frame) {
  uint8_t *p = malloc(BYTES);
  CHECK(p);
  uint32_t s = 0x9e3779b9;
  for (int y = 0; y < H; y++)
    for (int x = 0; x < W; x++) {
      uint8_t *v = p + 4 * (y * W + x);
      s ^= s << 13;
      s ^= s >> 17;
      s ^= s << 5;
      v[3] = 255;
      switch (frame) {
      case 0:
        v[0] = x * 255 / W;
        v[1] = y * 255 / H;
        v[2] = (x + y) * 255 / (W + H);
        break;
      case 1: {
        int cell = (x / 160 + y / 90 * 7) % 16;
        int edge = (x % 160 < 3 || y % 90 < 3);
        v[0] = edge ? 255 : cell * 13;
        v[1] = edge ? 255 : cell * 7;
        v[2] = edge ? 255 : 185;
        v[3] = edge ? 100 : 255;
        break;
      }
      case 2:
        v[0] = s;
        v[1] = s >> 8;
        v[2] = s >> 16;
        break;
      default: {
        int grain = s & 7;
        int shade = ((x - 950) * (x - 950) + (y - 500) * (y - 500)) / 18000;
        v[0] = 80 + x / 13 - shade + grain;
        v[1] = 90 + y / 7 - shade + grain;
        v[2] = 170 - shade + grain;
        v[3] = x * 255 / W;
      }
      }
    }
  return p;
}
#include <tmmintrin.h>
static __m128i two(const uint8_t *p) {
  __m128i pairs =
      _mm_setr_epi8(0, 4, 1, 5, 2, 6, 3, 7, 8, 12, 9, 13, 10, 14, 11, 15);
  __m128i ones = _mm_set1_epi8(1);
  __m128i a = _mm_shuffle_epi8(_mm_loadu_si128((const __m128i *)p), pairs);
  __m128i b =
      _mm_shuffle_epi8(_mm_loadu_si128((const __m128i *)(p + 4 * W)), pairs);
  __m128i sum =
      _mm_add_epi16(_mm_maddubs_epi16(a, ones), _mm_maddubs_epi16(b, ones));
  return _mm_srli_epi16(_mm_add_epi16(sum, _mm_set1_epi16(2)), 2);
}
static uint8_t *half(const uint8_t *p) {
  uint8_t *out = malloc(BYTES / 4);
  CHECK(out);
  for (int y = 0; y < H; y += 2)
    for (int x = 0; x < W; x += 8) {
      const uint8_t *src = p + 4 * (y * W + x);
      __m128i v = _mm_packus_epi16(two(src), two(src + 16));
      _mm_storeu_si128((__m128i *)(out + 4 * (y / 2 * W / 2 + x / 2)), v);
    }
  return out;
}
static uint8_t *decode(const void *src, size_t len) {
  png_image im = {.version = PNG_IMAGE_VERSION};
  CHECK(png_image_begin_read_from_memory(&im, src, len));
  CHECK(im.width == W && im.height == H);
  im.format = PNG_FORMAT_RGBA;
  uint8_t *data = malloc(BYTES);
  CHECK(data && png_image_finish_read(&im, NULL, data, 0, NULL));
  png_image_free(&im);
  return data;
}
int main(int argc, char **argv) {
  uint64_t qe = 0, qd = 0, pe = 0, pd = 0, rs = 0;
  for (int i = 0; i < 4; i++) {
    uint8_t *data = fixture(i);
    png_alloc_size_t size = BYTES * 2;
    if (argc == 2 && !strcmp(argv[1], "verify")) {
      void *png = malloc(size);
      CHECK(png);
      char path[64];
      snprintf(path, sizeof path, "%d.hirsel.png", i);
      FILE *f = fopen(path, "rb");
      CHECK(f);
      size_t n = fread(png, 1, size, f);
      CHECK(feof(f) && fclose(f) == 0);
      uint8_t *p = decode(png, n);
      CHECK(!memcmp(p, data, BYTES));
      free(p);
      free(data);
      free(png);
      continue;
    }
    qoi_desc desc = {W, H, 4, QOI_SRGB}, d;
    int n;
    uint64_t t = now();
    void *q = qoi_encode(data, &desc, &n);
    qe += now() - t;
    CHECK(q);
    t = now();
    void *decoded = qoi_decode(q, n, &d, 4);
    qd += now() - t;
    CHECK(decoded && d.width == W && d.height == H &&
          !memcmp(data, decoded, BYTES));
    png_image im = {.version = PNG_IMAGE_VERSION,
                    .width = W,
                    .height = H,
                    .format = PNG_FORMAT_RGBA};
    t = now();
    void *png = malloc(size);
    CHECK(png);
    CHECK(png_image_write_to_memory(&im, png, &size, 0, data, 0, NULL));
    pe += now() - t;
    t = now();
    uint8_t *p = decode(png, size);
    pd += now() - t;
    CHECK(!memcmp(p, data, BYTES));
    t = now();
    uint8_t *out = half(p);
    rs += now() - t;
    save(i, "rgba", data, BYTES);
    save(i, "qoi", q, n);
    save(i, "png", png, size);
    save(i, "half", out, BYTES / 4);
    free(data);
    free(q);
    free(decoded);
    free(png);
    free(p);
    free(out);
  }
  if (argc == 1)
    printf("qoi-encode %lu\nqoi-decode %lu\npng-encode %lu\npng-decode "
           "%lu\nresize %lu\n",
           qe, qd, pe, pd, rs);
}
