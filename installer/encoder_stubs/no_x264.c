/* EvoInterpreter does not encode video. This file takes the place of libx264 (GPL) beside FFmpeg's avcodec library:
   the names avcodec links to exist, and opening the encoder fails. It contains no x264 code. */
#include <stddef.h>
#define API __declspec(dllexport)
API const char x264_levels[256] = {0};
API void x264_param_default(void *p) { (void)p; }
API int x264_param_default_preset(void *p, const char *a, const char *b) { (void)p; (void)a; (void)b; return -1; }
API int x264_param_parse(void *p, const char *a, const char *b) { (void)p; (void)a; (void)b; return -1; }
API int x264_param_apply_profile(void *p, const char *a) { (void)p; (void)a; return -1; }
API void x264_param_apply_fastfirstpass(void *p) { (void)p; }
API void x264_param_cleanup(void *p) { (void)p; }
API void x264_picture_init(void *p) { (void)p; }
API void *x264_encoder_open_165(void *p) { (void)p; return NULL; }
API int x264_encoder_reconfig(void *h, void *p) { (void)h; (void)p; return -1; }
API int x264_encoder_headers(void *h, void **n, int *c) { (void)h; (void)n; (void)c; return -1; }
API int x264_encoder_encode(void *h, void **n, int *c, void *a, void *b) { (void)h; (void)n; (void)c; (void)a; (void)b; return -1; }
API int x264_encoder_delayed_frames(void *h) { (void)h; return 0; }
API int x264_encoder_maximum_delayed_frames(void *h) { (void)h; return 0; }
API void x264_encoder_close(void *h) { (void)h; }
