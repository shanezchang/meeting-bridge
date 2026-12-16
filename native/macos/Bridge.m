#import "Bridge.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// A bounded FIFO between native audio callbacks and the Python worker. No Python
// code is called from a Core Audio or ScreenCaptureKit callback.
@implementation MBSource {
    NSMutableData *_pcm;
    NSString *_error;
}

- (void)submit:(const void *)pcm length:(size_t)length {
    @synchronized (self) {
        // While prompting for the second permission, discard pre-session samples.
        if (!_pcm || _error || !length) return;
        if (length > 72000 - _pcm.length) { // 1.5 s at 24 kHz
            _error = @"音频采集积压，已停止。请重新开始。";
            return;
        }
        [_pcm appendBytes:pcm length:length];
    }
}

- (void)fail:(NSString *)message {
    @synchronized (self) {
        if (!_error) _error = [message copy];
    }
}

- (int)read:(void *)bytes length:(int)length error:(char *)error capacity:(int)capacity {
    @synchronized (self) {
        if (_error) {
            MBSetError(error, capacity, _error);
            return -1;
        }
        if (!_pcm) _pcm = [NSMutableData dataWithCapacity:4800];
        if (_pcm.length < (NSUInteger)length) return 0;
        memcpy(bytes, _pcm.bytes, length);
        [_pcm replaceBytesInRange:NSMakeRange(0, length) withBytes:NULL length:0];
        return length;
    }
}

- (void)stop {}
@end

BOOL MBWaitForStart(dispatch_semaphore_t event, int timeoutMs, MBCancelled cancelled) {
    // A permission panel may stay up long after the user clicks Stop or quits Qt.
    for (int elapsed = 0; elapsed < timeoutMs && !cancelled(); elapsed += 50) {
        if (!dispatch_semaphore_wait(event, dispatch_time(DISPATCH_TIME_NOW, 50 * NSEC_PER_MSEC)))
            return !cancelled();
    }
    return NO;
}

void MBSetError(char *error, int capacity, NSString *message) {
    if (error && capacity > 0) snprintf(error, capacity, "%s", message.UTF8String ?: "");
}

char *MBJSON(id object) {
    NSData *data = [NSJSONSerialization dataWithJSONObject:object options:0 error:nil];
    return data ? strndup(data.bytes, data.length) : NULL;
}

void MBFree(void *bytes, int length) {
    if (length > 0) {
        volatile unsigned char *p = bytes;
        for (int i = 0; i < length; ++i) p[i] = 0;
    }
    free(bytes);
}

int MBRead(void *handle, void *bytes, int length, char *error, int capacity) {
    @autoreleasepool {
        return [(__bridge MBSource *)handle read:bytes length:length error:error capacity:capacity];
    }
}

void MBStop(void *handle) {
    @autoreleasepool {
        MBSource *source = (__bridge_transfer MBSource *)handle;
        [source stop];
    }
}
