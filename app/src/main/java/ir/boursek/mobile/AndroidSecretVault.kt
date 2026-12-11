package ir.boursek.mobile

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.AtomicFile
import android.util.Base64
import org.json.JSONObject
import java.io.File
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

data class BoursekCredentials(val brsKey: String, val fundaiKey: String)

/** AES-GCM encrypted credential store. Ciphertext is in noBackupFilesDir; AES key stays in Android Keystore. */
object AndroidSecretVault {
    private const val KEY_ALIAS = "boursek.android.v1"
    private const val STORE_NAME = "boursek-credentials.enc"
    private const val TRANSFORMATION = "AES/GCM/NoPadding"

    private fun keyStore(): KeyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    private fun getOrCreateKey(): SecretKey {
        val store = keyStore()
        val existing = store.getKey(KEY_ALIAS, null) as? SecretKey
        if (existing != null) return existing
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .setRandomizedEncryptionRequired(true)
                .build()
        )
        return generator.generateKey()
    }

    private fun file(context: Context) = AtomicFile(File(context.noBackupFilesDir, STORE_NAME))

    @Synchronized
    fun save(context: Context, brsKey: String, fundaiKey: String = "") {
        require(brsKey.trim().length >= 8) { "کلید BRS معتبر نیست." }
        val json = JSONObject()
            .put("version", 1)
            .put("brs_api_key", brsKey.trim())
            .put("fundai_api_key", fundaiKey.trim())
            .toString()
            .toByteArray(Charsets.UTF_8)
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, getOrCreateKey())
        val encrypted = cipher.doFinal(json)
        val payload = JSONObject()
            .put("version", 1)
            .put("iv", Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
            .put("ciphertext", Base64.encodeToString(encrypted, Base64.NO_WRAP))
            .toString()
            .toByteArray(Charsets.UTF_8)
        val atomic = file(context)
        var stream = atomic.startWrite()
        try {
            stream.write(payload)
            atomic.finishWrite(stream)
        } catch (e: Exception) {
            atomic.failWrite(stream)
            throw e
        }
    }

    @Synchronized
    fun load(context: Context): BoursekCredentials? {
        val atomic = file(context)
        if (!atomic.baseFile.exists()) return null
        val payload = JSONObject(String(atomic.openRead().use { it.readBytes() }, Charsets.UTF_8))
        val iv = Base64.decode(payload.getString("iv"), Base64.NO_WRAP)
        val ciphertext = Base64.decode(payload.getString("ciphertext"), Base64.NO_WRAP)
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.DECRYPT_MODE, getOrCreateKey(), GCMParameterSpec(128, iv))
        val plain = JSONObject(String(cipher.doFinal(ciphertext), Charsets.UTF_8))
        val brs = plain.optString("brs_api_key")
        if (brs.isBlank()) return null
        return BoursekCredentials(brs, plain.optString("fundai_api_key"))
    }

    fun hasCredentials(context: Context): Boolean = try {
        !load(context)?.brsKey.isNullOrBlank()
    } catch (_: Exception) {
        false
    }
}
