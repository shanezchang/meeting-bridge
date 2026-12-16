#define __STDC_WANT_LIB_EXT1__ 1
#import "Bridge.h"
#import <Security/Security.h>
#import <CommonCrypto/CommonCryptor.h>
#import <CommonCrypto/CommonDigest.h>
#import <CommonCrypto/CommonHMAC.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

static NSString *const GeminiAccount = @"gemini-api-key";
static NSString *const GlossaryAccount = @"glossary-keys-v1";

// The local, per-user macOS keychain works without a provisioning profile.
// Leave the item's default application ACL intact; do not opt into iCloud sync.
static NSMutableDictionary *item(NSString *account) {
    return [@{
        (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
        (__bridge id)kSecAttrService: @"dev.walle.yisheng",
        (__bridge id)kSecAttrAccount: account,
        (__bridge id)kSecUseDataProtectionKeychain: @NO,
    } mutableCopy];
}

static OSStatus readSecret(NSString *account, NSData **secret) {
    NSMutableDictionary *query = item(account);
    query[(__bridge id)kSecMatchLimit] = (__bridge id)kSecMatchLimitOne;
    query[(__bridge id)kSecReturnData] = @YES;
    CFTypeRef result = NULL;
    OSStatus status = SecItemCopyMatching((__bridge CFDictionaryRef)query, &result);
    *secret = CFBridgingRelease(result);
    if (status == errSecSuccess && ![*secret isKindOfClass:NSData.class]) return errSecDecode;
    return status;
}

static OSStatus insertSecret(NSString *account, NSData *secret) {
    NSMutableDictionary *attributes = item(account);
    attributes[(__bridge id)kSecValueData] = secret;
    return SecItemAdd((__bridge CFDictionaryRef)attributes, NULL);
}

int MBHasKey(void) {
    @autoreleasepool {
        // Match metadata only. Never read the password or request authorization while idle.
        NSMutableDictionary *query = item(GeminiAccount);
        query[(__bridge id)kSecMatchLimit] = (__bridge id)kSecMatchLimitOne;
        query[(__bridge id)kSecUseAuthenticationUI] = (__bridge id)kSecUseAuthenticationUISkip;
        return SecItemCopyMatching((__bridge CFDictionaryRef)query, NULL) == errSecSuccess;
    }
}

enum { MaxTokenBytes = 4096 };

static BOOL validToken(const uint8_t *bytes, size_t length) {
    if (!bytes || !length || length > MaxTokenBytes) return NO;
    // Gemini tokens are printable ASCII, without spaces, controls or embedded NULs.
    for (size_t i = 0; i < length; ++i) {
        if (bytes[i] < 0x21 || bytes[i] > 0x7e) return NO;
    }
    return YES;
}

char *MBGetKey(void) {
    @autoreleasepool {
        NSData *token = nil;
        if (readSecret(GeminiAccount, &token) != errSecSuccess ||
            !validToken(token.bytes, token.length)) return NULL;
        // Keychain blobs have no trailing NUL. Make one bounded, caller-owned copy.
        return strndup(token.bytes, token.length);
    }
}

int MBSetKey(const char *value) {
    @autoreleasepool {
        if (!value) return 0;
        size_t length = strnlen(value, MaxTokenBytes + 1);
        if (!validToken((const uint8_t *)value, length)) return 0;
        NSData *token = [NSData dataWithBytesNoCopy:(void *)value length:length freeWhenDone:NO];
        if (!token) return 0;
        OSStatus status = insertSecret(GeminiAccount, token);
        if (status == errSecDuplicateItem) {
            NSDictionary *changes = @{(__bridge id)kSecValueData: token};
            status = SecItemUpdate((__bridge CFDictionaryRef)item(GeminiAccount),
                                   (__bridge CFDictionaryRef)changes);
        }
        return status == errSecSuccess;
    }
}

// v1: magic/version | random IV | AES-256-CBC/PKCS#7 ciphertext | HMAC-SHA256.
// The tag authenticates everything before it, including the version and IV.
static const uint8_t Magic[] = {'Y', 'S', 'G', 1};
enum {
    KeyBytes = kCCKeySizeAES256,
    BlockBytes = kCCBlockSizeAES128,
    TagBytes = CC_SHA256_DIGEST_LENGTH,
    HeaderBytes = sizeof(Magic) + BlockBytes,
    MaxPayload = 1024 * 1024, // More than 500 pairs of 60 characters each, plus JSON.
};

static void eraseKeys(NSMutableData *keys) {
    memset_s(keys.mutableBytes, keys.length, 0, keys.length);
}

static NSMutableData *randomKeys(void) {
    // Two independent 256-bit keys, kept together as one atomic Keychain item.
    NSMutableData *keys = [NSMutableData dataWithLength:2 * KeyBytes];
    if (!keys) return nil;
    if (SecRandomCopyBytes(kSecRandomDefault, keys.length, keys.mutableBytes) != errSecSuccess) {
        eraseKeys(keys);
        return nil;
    }
    return keys;
}

static NSData *glossaryKeys(BOOL create) {
    NSData *keys = nil;
    OSStatus status = readSecret(GlossaryAccount, &keys);
    if (create && status == errSecItemNotFound) {
        NSMutableData *fresh = randomKeys();
        if (!fresh) return nil;
        status = insertSecret(GlossaryAccount, fresh);
        eraseKeys(fresh);
        if (status != errSecSuccess && status != errSecDuplicateItem) return nil;
        // Always use the persisted key, even if another writer won the insert race.
        status = readSecret(GlossaryAccount, &keys);
    }
    return status == errSecSuccess && keys.length == 2 * KeyBytes ? keys : nil;
}

static void authenticate(NSData *keys, const void *bytes, size_t length, uint8_t *tag) {
    const uint8_t *macKey = (const uint8_t *)keys.bytes + KeyBytes;
    CCHmac(kCCHmacAlgSHA256, macKey, KeyBytes, bytes, length, tag);
}

static uint8_t *sealEnvelope(NSData *keys, const void *bytes, size_t length, int *outLength) {
    size_t capacity = length + BlockBytes;
    uint8_t *file = malloc(HeaderBytes + capacity + TagBytes);
    if (!file) return NULL;
    memcpy(file, Magic, sizeof(Magic));
    uint8_t *iv = file + sizeof(Magic);
    size_t written = 0;
    if (SecRandomCopyBytes(kSecRandomDefault, BlockBytes, iv) != errSecSuccess ||
        CCCrypt(kCCEncrypt, kCCAlgorithmAES, kCCOptionPKCS7Padding, keys.bytes, KeyBytes,
                iv, bytes, length, file + HeaderBytes, capacity, &written) != kCCSuccess) {
        free(file);
        return NULL;
    }
    size_t signedLength = HeaderBytes + written;
    authenticate(keys, file, signedLength, file + signedLength);
    *outLength = (int)(signedLength + TagBytes);
    return file;
}

static BOOL validEnvelope(const uint8_t *file, int length) {
    return file && length >= HeaderBytes + BlockBytes + TagBytes &&
           length <= HeaderBytes + MaxPayload + BlockBytes + TagBytes &&
           (length - HeaderBytes - TagBytes) % BlockBytes == 0 &&
           memcmp(file, Magic, sizeof(Magic)) == 0;
}

static void *openEnvelope(NSData *keys, const uint8_t *file, int length, int *outLength) {
    size_t signedLength = (size_t)length - TagBytes;
    size_t cipherLength = signedLength - HeaderBytes;
    uint8_t expected[TagBytes];
    authenticate(keys, file, signedLength, expected);
    if (timingsafe_bcmp(expected, file + signedLength, TagBytes) != 0) return NULL;

    void *plain = malloc(cipherLength);
    if (!plain) return NULL;
    size_t written = 0;
    if (CCCrypt(kCCDecrypt, kCCAlgorithmAES, kCCOptionPKCS7Padding, keys.bytes, KeyBytes,
                file + sizeof(Magic), file + HeaderBytes, cipherLength,
                plain, cipherLength, &written) != kCCSuccess || written > MaxPayload) {
        memset_s(plain, cipherLength, 0, cipherLength);
        free(plain);
        return NULL;
    }
    *outLength = (int)written;
    return plain;
}

void *MBProtect(const void *bytes, int length, int *outLength) {
    @autoreleasepool {
        if (!outLength) return NULL;
        *outLength = 0;
        if (!bytes || length < 0 || length > MaxPayload) return NULL;
        NSData *keys = glossaryKeys(YES);
        return keys ? sealEnvelope(keys, bytes, (size_t)length, outLength) : NULL;
    }
}

void *MBUnprotect(const void *bytes, int length, int *outLength) {
    @autoreleasepool {
        if (!outLength) return NULL;
        *outLength = 0;
        if (!validEnvelope(bytes, length)) return NULL;
        NSData *keys = glossaryKeys(NO);
        return keys ? openEnvelope(keys, bytes, length, outLength) : NULL;
    }
}

int MBTestCrypto(void) {
    @autoreleasepool {
        // Exercise the same envelope code in memory, without opening the Keychain.
        static const uint8_t sample[] = "Duologue\0glossary round trip across multiple blocks";
        NSMutableData *keys = randomKeys();
        if (!keys) return 0;
        int length = 0, count = 0;
        uint8_t *file = sealEnvelope(keys, sample, sizeof(sample), &length);
        BOOL ok = validEnvelope(file, length);
        if (ok) {
            void *plain = openEnvelope(keys, file, length, &count);
            ok = plain && count == (int)sizeof(sample) && memcmp(plain, sample, sizeof(sample)) == 0;
            free(plain);
            // Flip the IV, first ciphertext byte and final tag byte independently.
            const size_t offsets[] = {sizeof(Magic), HeaderBytes, (size_t)length - 1};
            for (size_t i = 0; ok && i < sizeof(offsets) / sizeof(offsets[0]); ++i) {
                file[offsets[i]] ^= 1;
                plain = openEnvelope(keys, file, length, &count);
                file[offsets[i]] ^= 1;
                ok = plain == NULL;
                free(plain);
            }
        }
        free(file);
        eraseKeys(keys);
        return ok;
    }
}
