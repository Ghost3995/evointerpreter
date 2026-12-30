/* EvoInterpreter does not encode video. This file takes the place of libx265 (GPL) beside FFmpeg's avcodec library:
   the one name avcodec links to exists and reports that no encoder is available. It contains no x265 code. */
#include <stddef.h>
__declspec(dllexport) const void *x265_api_get_217(int bit_depth) { (void)bit_depth; return NULL; }
