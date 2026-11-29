#pragma once

// Minimal ESP32-S3 PIE SIMD capability shim for bitbank2/JPEGDEC
// (allows s3_simd_{420,444,dequant}.S to enable S3 SIMD without pulling in full esp-dsp).
#if defined(CONFIG_IDF_TARGET_ESP32S3) || defined(ARDUINO_ESP32S3_DEV)
#define dsps_fft2r_sc16_aes3_enabled 1
#else
#define dsps_fft2r_sc16_aes3_enabled 0
#endif
