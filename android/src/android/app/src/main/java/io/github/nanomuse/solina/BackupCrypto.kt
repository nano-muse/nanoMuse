package io.github.nanomuse.solina

import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.PBEKeySpec
import javax.crypto.spec.SecretKeySpec

/**
 * Encrypted backup file (items 18 and 22): chats, memory, skills and settings move to
 * a new phone as one file plus a password only the user knows. AES-GCM with a key
 * derived from the password; a wrong password fails loudly, never silently.
 * Format: magic "SOLINA1" + salt(16) + iv(12) + ciphertext.
 */
object BackupCrypto {
    private val magic = "SOLINA1".toByteArray(Charsets.UTF_8)
    private const val ITERATIONS = 120_000

    private fun key(password: CharArray, salt: ByteArray): SecretKeySpec {
        val spec = PBEKeySpec(password, salt, ITERATIONS, 256)
        val bytes = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256")
            .generateSecret(spec).encoded
        return SecretKeySpec(bytes, "AES")
    }

    fun encrypt(plain: ByteArray, password: CharArray): ByteArray {
        val random = SecureRandom()
        val salt = ByteArray(16).also { random.nextBytes(it) }
        val iv = ByteArray(12).also { random.nextBytes(it) }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key(password, salt), GCMParameterSpec(128, iv))
        return magic + salt + iv + cipher.doFinal(plain)
    }

    fun decrypt(blob: ByteArray, password: CharArray): ByteArray {
        require(blob.size > magic.size + 28) { "backup file is too small" }
        require(blob.copyOfRange(0, magic.size).contentEquals(magic)) {
            "not a Solina backup file"
        }
        val salt = blob.copyOfRange(magic.size, magic.size + 16)
        val iv = blob.copyOfRange(magic.size + 16, magic.size + 28)
        val cipherText = blob.copyOfRange(magic.size + 28, blob.size)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(password, salt), GCMParameterSpec(128, iv))
        return cipher.doFinal(cipherText)
    }
}
