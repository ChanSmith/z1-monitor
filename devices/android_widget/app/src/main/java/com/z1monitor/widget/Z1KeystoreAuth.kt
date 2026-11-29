package com.z1monitor.widget

import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.PrivateKey
import java.security.Signature
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.security.spec.ECGenParameterSpec
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocketFactory
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

object Z1KeystoreAuth {
    private const val ANDROID_KEYSTORE = "AndroidKeyStore"
    private const val KEY_ALIAS = "z1_monitor_device_key_p256"

    private fun ensureKeyPair(): KeyStore.PrivateKeyEntry {
        val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        val existing = ks.getEntry(KEY_ALIAS, null) as? KeyStore.PrivateKeyEntry
        if (existing != null) {
            return existing
        }
        val kpg = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, ANDROID_KEYSTORE)
        val spec = KeyGenParameterSpec.Builder(
            KEY_ALIAS,
            KeyProperties.PURPOSE_SIGN or KeyProperties.PURPOSE_VERIFY,
        )
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            .setDigests(KeyProperties.DIGEST_SHA256)
            .build()
        kpg.initialize(spec)
        kpg.generateKeyPair()
        return ks.getEntry(KEY_ALIAS, null) as KeyStore.PrivateKeyEntry
    }

    fun getPublicKeySpkiB64(): String {
        val entry = ensureKeyPair()
        val encoded = entry.certificate.publicKey.encoded
        return Base64.encodeToString(encoded, Base64.NO_WRAP)
    }

    fun getKeyId(): String {
        val entry = ensureKeyPair()
        val digest = MessageDigest.getInstance("SHA-256").digest(entry.certificate.publicKey.encoded)
        return digest.joinToString("") { "%02x".format(it) }.take(16)
    }

    fun getDeviceLabel(): String {
        val model = Build.MODEL?.trim().orEmpty()
        return if (model.isNotEmpty()) model else "Android Device"
    }

    fun signChallenge(challengeId: String, nonce: String): String {
        val entry = ensureKeyPair()
        val privateKey: PrivateKey = entry.privateKey
        val sig = Signature.getInstance("SHA256withECDSA")
        sig.initSign(privateKey)
        sig.update("$challengeId:$nonce".toByteArray(Charsets.UTF_8))
        return Base64.encodeToString(sig.sign(), Base64.NO_WRAP)
    }

    fun createPinnedSslSocketFactory(expectedSha256Hex: String): Pair<SSLSocketFactory, HostnameVerifier> {
        val expected = expectedSha256Hex.trim().lowercase()
        val trustManager = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) = Unit

            override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
                if (chain.isNullOrEmpty() || expected.length != 64) {
                    throw CertificateException("Missing server certificate or pinned fingerprint")
                }
                val leaf = chain[0]
                val fp = MessageDigest.getInstance("SHA-256")
                    .digest(leaf.encoded)
                    .joinToString("") { "%02x".format(it) }
                if (!MessageDigest.isEqual(fp.toByteArray(), expected.toByteArray())) {
                    throw CertificateException("Pinned TLS certificate mismatch")
                }
            }

            override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
        }
        val sslCtx = SSLContext.getInstance("TLS")
        sslCtx.init(null, arrayOf<TrustManager>(trustManager), null)
        val verifier = HostnameVerifier { _, session ->
            try {
                val certs = session.peerCertificates
                if (certs.isEmpty()) return@HostnameVerifier false
                val leaf = certs[0] as? X509Certificate ?: return@HostnameVerifier false
                val fp = MessageDigest.getInstance("SHA-256")
                    .digest(leaf.encoded)
                    .joinToString("") { "%02x".format(it) }
                fp.equals(expected, ignoreCase = true)
            } catch (_: Exception) {
                false
            }
        }
        return sslCtx.socketFactory to verifier
    }
}
