package ir.shahab.newsassistant

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.json.JSONObject
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * The FPL access token, encrypted with an AES-GCM key kept in the Android Keystore,
 * so the sign-in survives app restarts. It never leaves the device except in requests
 * to fantasy.premierleague.com.
 */
class TokenStore(ctx: Context) {
    data class Tok(val token: String, val expMs: Long)

    private val prefs = ctx.getSharedPreferences("fpl_auth", Context.MODE_PRIVATE)

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        val kg = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        kg.init(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
        )
        return kg.generateKey()
    }

    @Synchronized
    fun save(t: Tok) {
        try {
            val c = Cipher.getInstance("AES/GCM/NoPadding")
            c.init(Cipher.ENCRYPT_MODE, key())
            val ct = c.doFinal(JSONObject().put("t", t.token).put("e", t.expMs).toString().toByteArray(Charsets.UTF_8))
            prefs.edit()
                .putString("iv", Base64.encodeToString(c.iv, Base64.NO_WRAP))
                .putString("ct", Base64.encodeToString(ct, Base64.NO_WRAP))
                .putBoolean("ever", true)
                .apply()
        } catch (e: Exception) {
            // keystore trouble: keep nothing rather than a plain copy
        }
    }

    @Synchronized
    fun load(): Tok? {
        val iv = prefs.getString("iv", null) ?: return null
        val ct = prefs.getString("ct", null) ?: return null
        return try {
            val c = Cipher.getInstance("AES/GCM/NoPadding")
            c.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, Base64.decode(iv, Base64.NO_WRAP)))
            val o = JSONObject(String(c.doFinal(Base64.decode(ct, Base64.NO_WRAP)), Charsets.UTF_8))
            Tok(o.getString("t"), o.optLong("e", 0L))
        } catch (e: Exception) {
            clearToken(); null
        }
    }

    /** true once the user has signed in through the app (until logout) */
    fun everLoggedIn(): Boolean = prefs.getBoolean("ever", false)

    var entry: Long
        get() = prefs.getLong("entry", 0L)
        set(v) { prefs.edit().putLong("entry", v).apply() }

    var expired: Boolean
        get() = prefs.getBoolean("expired", false)
        set(v) { prefs.edit().putBoolean("expired", v).apply() }

    @Synchronized
    fun clearToken() { prefs.edit().remove("iv").remove("ct").apply() }

    @Synchronized
    fun clearAll() { prefs.edit().clear().apply() }

    companion object {
        private const val ALIAS = "fpl_token_key"

        /** exp (ms) from a JWT payload; 0 when it is not a JWT */
        fun jwtExpMs(token: String): Long = try {
            val p = token.split(".")
            if (p.size < 2) 0L else {
                val json = String(Base64.decode(p[1], Base64.URL_SAFE or Base64.NO_PADDING or Base64.NO_WRAP), Charsets.UTF_8)
                JSONObject(json).optLong("exp", 0L) * 1000L
            }
        } catch (e: Exception) { 0L }
    }
}
