package com.z1monitor.widget

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream

class Z1CameraStreamTest {

    @Test
    fun buildStreamUrlFormatsLanAndRemoteWithEnhanceAndZoom() {
        assertEquals(
            "http://192.168.1.100:8421/api/monitor/camera/stream?w=0&h=0&q=75&fps=12&enhance=0",
            Z1CameraStream.buildStreamUrl(
                baseUrl = "http://192.168.1.100:8421/",
                enhance = false,
                zoom2x = false,
            ),
        )
        assertEquals(
            "https://z1.example.com:8443/api/monitor/camera/stream?w=0&h=0&q=75&fps=12&enhance=1&crop=160,120,320,240",
            Z1CameraStream.buildStreamUrl(
                baseUrl = "https://z1.example.com:8443",
                enhance = true,
                zoom2x = true,
            ),
        )
    }

    @Test
    fun mjpegFrameReaderParsesMultipleContentLengthParts() {
        val jpeg1 = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0x01, 0x02, 0x03, 0xFF.toByte(), 0xD9.toByte())
        val jpeg2 = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0x10, 0x20, 0x30, 0x40, 0xFF.toByte(), 0xD9.toByte())

        val raw = ByteArrayOutputStream()
        raw.write(
            ("--frame\r\n" +
                "Content-Type: image/jpeg\r\n" +
                "Content-Length: ${jpeg1.size}\r\n" +
                "X-Camera-Seq: 1\r\n\r\n").toByteArray(Charsets.US_ASCII),
        )
        raw.write(jpeg1)
        raw.write("\r\n".toByteArray(Charsets.US_ASCII))
        raw.write(
            ("--frame\r\n" +
                "Content-Type: image/jpeg\r\n" +
                "Content-Length: ${jpeg2.size}\r\n" +
                "X-Camera-Seq: 2\r\n\r\n").toByteArray(Charsets.US_ASCII),
        )
        raw.write(jpeg2)
        raw.write("\r\n".toByteArray(Charsets.US_ASCII))

        val reader = MjpegFrameReader(ByteArrayInputStream(raw.toByteArray()))
        assertArrayEquals(jpeg1, reader.readNextFrame())
        assertArrayEquals(jpeg2, reader.readNextFrame())
        assertNull(reader.readNextFrame())
    }

    @Test
    fun mjpegFrameReaderFallsBackToJpegSoiEoiWithoutContentLength() {
        val jpeg = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0x55, 0x66, 0x77, 0xFF.toByte(), 0xD9.toByte())
        val raw = ByteArrayOutputStream()
        raw.write("--frame\r\nContent-Type: image/jpeg\r\n\r\n".toByteArray(Charsets.US_ASCII))
        raw.write(jpeg)
        raw.write("\r\n--frame--\r\n".toByteArray(Charsets.US_ASCII))

        val reader = MjpegFrameReader(ByteArrayInputStream(raw.toByteArray()))
        assertArrayEquals(jpeg, reader.readNextFrame())
        assertNull(reader.readNextFrame())
    }

    @Test
    fun mjpegFrameReaderStopsImmediatelyWhenCancelled() {
        val jpeg = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0x01, 0xFF.toByte(), 0xD9.toByte())
        val raw = ("--frame\r\nContent-Length: ${jpeg.size}\r\n\r\n").toByteArray(Charsets.US_ASCII) + jpeg
        val reader = MjpegFrameReader(ByteArrayInputStream(raw))
        assertNull(reader.readNextFrame { true })
    }
}
