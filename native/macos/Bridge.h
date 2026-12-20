#pragma once
#import <Foundation/Foundation.h>
#import <dispatch/dispatch.h>

// Python owns the returned handles and pulls complete PCM16 frames off the audio queues.
@interface MBSource : NSObject
- (void)submit:(const void *)pcm length:(size_t)length;
- (void)fail:(NSString *)message;
- (void)stop;
@end

char *MBJSON(id object);
void MBSetError(char *error, int capacity, NSString *message);
void MBFree(void *bytes, int length);
int MBRead(void *handle, void *bytes, int length, char *error, int capacity);
void MBStop(void *handle);

// Only called on the synchronous start thread, never retained by a stream.
typedef int (*MBCancelled)(void);
BOOL MBWaitForStart(dispatch_semaphore_t event, int timeoutMs, MBCancelled cancelled);
char *MBApplications(void);
char *MBDevices(void);
void *MBStartCapture(int pid, const char *bundleID, MBCancelled cancelled, char *error, int capacity);
// A NULL output selects input-only capture; a NULL mic selects headphone preview.
void *MBStartHardware(const char *micUID, const char *outputUID, MBCancelled cancelled, char *error, int capacity);
// Nonzero only if this enqueue trimmed queued or incoming speech.
int MBPlay(void *handle, const void *pcm, int length);
void MBClear(void *handle);
int MBQueuedBytes(void *handle);

int MBTestCrypto(void);
int MBHasKey(void);
char *MBGetKey(void);
int MBSetKey(const char *value);
void *MBProtect(const void *bytes, int length, int *outLength);
void *MBUnprotect(const void *bytes, int length, int *outLength);
