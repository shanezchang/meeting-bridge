#import "Bridge.h"
#import <AVFoundation/AVFoundation.h>
#import <AudioToolbox/AudioToolbox.h>
#import <CoreAudio/CoreAudio.h>
#import <dispatch/dispatch.h>
#include <stdbool.h>
#include <string.h>

// HAL metadata only. Never resolve a missing selection to a default device.
static AudioObjectPropertyAddress addressOf(AudioObjectPropertySelector key, AudioObjectPropertyScope scope) {
    return (AudioObjectPropertyAddress){key, scope, kAudioObjectPropertyElementMain};
}

static BOOL property(AudioObjectID object, AudioObjectPropertySelector key, void *value, UInt32 size) {
    AudioObjectPropertyAddress address = addressOf(key, kAudioObjectPropertyScopeGlobal);
    UInt32 n = size;
    return object && !AudioObjectGetPropertyData(object, &address, 0, NULL, &n, value) && n == size;
}

static UInt32 number(AudioObjectID object, AudioObjectPropertySelector key) {
    UInt32 value = 0;
    return property(object, key, &value, sizeof(value)) ? value : 0;
}

static NSString *text(AudioObjectID object, AudioObjectPropertySelector key) {
    CFStringRef value = NULL;
    if (!property(object, key, &value, sizeof(value))) return nil;
    return CFBridgingRelease(value);
}

static AudioDeviceID resolve(NSString *uid) {
    AudioObjectPropertyAddress address = addressOf(kAudioHardwarePropertyTranslateUIDToDevice,
                                                  kAudioObjectPropertyScopeGlobal);
    CFStringRef key = (__bridge CFStringRef)uid;
    AudioDeviceID device = 0;
    UInt32 n = sizeof(device);
    if (!uid.length || AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, sizeof(key),
                                                 &key, &n, &device)) return 0;
    return device;
}

// Require one unambiguous stream per selected direction, not just the first pin.
static AudioStreamID streamFor(AudioDeviceID device, AudioObjectPropertyScope scope) {
    AudioObjectPropertyAddress address = addressOf(kAudioDevicePropertyStreams, scope);
    AudioStreamID stream = 0;
    UInt32 n = 0;
    if (AudioObjectGetPropertyDataSize(device, &address, 0, NULL, &n) || n != sizeof(stream) ||
        AudioObjectGetPropertyData(device, &address, 0, NULL, &n, &stream)) return 0;
    return stream;
}

static BOOL stereo(AudioStreamID stream) {
    AudioStreamBasicDescription format;
    return property(stream, kAudioStreamPropertyVirtualFormat, &format, sizeof(format)) &&
           format.mChannelsPerFrame == 2;
}

enum { Mic = 1, Phones = 2, Cable = 4 };

static unsigned roles(AudioDeviceID device, NSString *uid, NSString *name) {
    if (!uid.length || !name.length || !number(device, kAudioDevicePropertyDeviceIsAlive)) return 0;
    UInt32 transport = number(device, kAudioDevicePropertyTransportType);
    if (transport == kAudioDeviceTransportTypeVirtual) {
        // ExistentialAudio/BlackHole: kDevice_UID and kDevice_ModelUID, %ich = 2ch.
        return [uid isEqualToString:@"BlackHole2ch_UID"] &&
               [text(device, kAudioDevicePropertyModelUID) isEqualToString:@"BlackHole2ch_ModelUID"] &&
               stereo(streamFor(device, kAudioDevicePropertyScopeInput)) &&
               stereo(streamFor(device, kAudioDevicePropertyScopeOutput)) ? Cable : 0;
    }
    if (transport != kAudioDeviceTransportTypeBuiltIn && transport != kAudioDeviceTransportTypeUSB &&
        transport != kAudioDeviceTransportTypeBluetooth && transport != kAudioDeviceTransportTypeBluetoothLE &&
        transport != kAudioDeviceTransportTypeThunderbolt && transport != kAudioDeviceTransportTypePCI &&
        transport != kAudioDeviceTransportTypeFireWire) return 0;
    if ([name localizedCaseInsensitiveContainsString:@"BlackHole"] ||
        [uid localizedCaseInsensitiveContainsString:@"BlackHole"]) return 0;

    UInt32 input = number(streamFor(device, kAudioDevicePropertyScopeInput), kAudioStreamPropertyTerminalType);
    UInt32 output = number(streamFor(device, kAudioDevicePropertyScopeOutput), kAudioStreamPropertyTerminalType);
    unsigned flags = 0;
    if (input == kAudioStreamTerminalTypeMicrophone || input == kAudioStreamTerminalTypeHeadsetMicrophone ||
        input == kAudioStreamTerminalTypeReceiverMicrophone) flags |= Mic;
    if (output == kAudioStreamTerminalTypeHeadphones) {
        // A shared speaker/headphone selector is not an isolated preview endpoint.
        AudioObjectPropertyAddress sources = addressOf(kAudioDevicePropertyDataSources, kAudioDevicePropertyScopeOutput);
        UInt32 size = 0;
        if (AudioObjectHasProperty(device, &sources) &&
            (AudioObjectGetPropertyDataSize(device, &sources, 0, NULL, &size) || size > sizeof(UInt32))) return flags;
        AudioObjectPropertyAddress jack = addressOf(kAudioDevicePropertyJackIsConnected, kAudioDevicePropertyScopeOutput);
        UInt32 connected = 0, n = sizeof(connected);
        if (!AudioObjectHasProperty(device, &jack) ||
            (!AudioObjectGetPropertyData(device, &jack, 0, NULL, &n, &connected) && connected)) flags |= Phones;
    }
    return flags;
}

static BOOL matches(AudioDeviceID device, NSString *uid, unsigned role) {
    return device && resolve(uid) == device && [text(device, kAudioDevicePropertyDeviceUID) isEqualToString:uid] &&
           (roles(device, uid, text(device, kAudioObjectPropertyName)) & role);
}

static BOOL safeDefaults(AudioDeviceID cable) {
    // An aggregate/multi-output device may include the cable. Fail closed if unreadable.
    const AudioObjectPropertySelector keys[] = {kAudioHardwarePropertyDefaultOutputDevice,
                                                kAudioHardwarePropertyDefaultSystemOutputDevice};
    for (int i = 0; i < 2; ++i) {
        AudioDeviceID device = number(kAudioObjectSystemObject, keys[i]);
        if (!device || device == cable) return NO;
        UInt32 type = number(device, kAudioDevicePropertyTransportType);
        if (!type || type == kAudioDeviceTransportTypeUnknown || type == kAudioDeviceTransportTypeVirtual ||
            type == kAudioDeviceTransportTypeAggregate) return NO;
    }
    return YES;
}

char *MBDevices(void) {
    @autoreleasepool {
        NSMutableArray *mics = [NSMutableArray array], *phones = [NSMutableArray array], *cables = [NSMutableArray array];
        AudioObjectPropertyAddress address = addressOf(kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal);
        UInt32 n = 0;
        BOOL blocked = NO;
        if (!AudioObjectGetPropertyDataSize(kAudioObjectSystemObject, &address, 0, NULL, &n) && n) {
            NSMutableData *list = [NSMutableData dataWithLength:n];
            AudioDeviceID *devices = list.mutableBytes;
            if (!AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, 0, NULL, &n, devices)) {
                for (UInt32 i = 0; i < n / sizeof(*devices); ++i) {
                    AudioDeviceID d = devices[i];
                    NSString *uid = text(d, kAudioDevicePropertyDeviceUID), *name = text(d, kAudioObjectPropertyName);
                    unsigned flags = roles(d, uid, name);
                    if (!flags || resolve(uid) != d) continue;
                    if (flags & Mic) [mics addObject:@[uid, name]];
                    if (flags & Phones) [phones addObject:@[uid, name]];
                    if (flags & Cable) {
                        [cables addObject:@[uid, name]];
                        blocked = !safeDefaults(d);
                    }
                }
            }
        }
        BOOL paired = cables.count > 0;
        return MBJSON(@{@"mics": mics, @"cables": cables, @"phones": phones,
                        @"cable_output": @(paired), @"cable_default": @(blocked)});
    }
}

static NSString *micPermission(MBCancelled cancelled) {
    if ([AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeAudio] == AVAuthorizationStatusNotDetermined) {
        NSString *usage = [[NSBundle mainBundle] objectForInfoDictionaryKey:@"NSMicrophoneUsageDescription"];
        if (![usage isKindOfClass:NSString.class] || !usage.length)
            return @"应用缺少麦克风用途说明，请使用完整的 Duologue 应用。";
        dispatch_semaphore_t done = dispatch_semaphore_create(0);
        [AVCaptureDevice requestAccessForMediaType:AVMediaTypeAudio completionHandler:^(__unused BOOL granted) {
            dispatch_semaphore_signal(done);
        }];
        if (!MBWaitForStart(done, 60000, cancelled))
            return @"等待麦克风授权超时，请确认权限后再开始。";
    }
    return [AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeAudio] == AVAuthorizationStatusAuthorized
           ? nil : @"请在系统设置的“隐私与安全性 → 麦克风”中允许 Duologue 访问。";
}

static BOOL boundTo(AudioQueueRef queue, NSString *uid) {
    CFStringRef current = NULL;
    UInt32 n = sizeof(current);
    if (AudioQueueGetProperty(queue, kAudioQueueProperty_CurrentDevice, &current, &n)) return NO;
    return [CFBridgingRelease(current) isEqualToString:uid];
}

static BOOL bindQueue(AudioQueueRef queue, NSString *uid) {
    CFStringRef key = (__bridge CFStringRef)uid;
    return !AudioQueueSetProperty(queue, kAudioQueueProperty_CurrentDevice, &key, sizeof(key)) && boundTo(queue, uid);
}

static BOOL running(AudioQueueRef queue) {
    UInt32 value = 0, n = sizeof(value);
    return !AudioQueueGetProperty(queue, kAudioQueueProperty_IsRunning, &value, &n) && value;
}

// Audio Queue performs sample rate/channel conversion. Reserve the in-flight
// 3 x 20 ms inside the thirty-second limit. Signed packed PCM is little-endian.
static const AudioStreamBasicDescription pcm24 = {
    .mSampleRate = 24000, .mFormatID = kAudioFormatLinearPCM,
    .mFormatFlags = kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
    .mBytesPerPacket = 2, .mFramesPerPacket = 1, .mBytesPerFrame = 2, .mChannelsPerFrame = 1, .mBitsPerChannel = 16
};
enum { Buffers = 3, OutBytes = 960, InBytes = 2400, MaxPlay = 30 * 24000 * 2 - Buffers * OutBytes };

@interface MBHardware : MBSource
- (NSString *)openMic:(NSString *)mic output:(NSString *)output cancelled:(MBCancelled)cancelled;
- (BOOL)play:(const void *)pcm length:(int)length;
- (void)clear;
@end

@implementation MBHardware {
    NSString *_micUID, *_outUID;
    AudioDeviceID _mic, _out;
    dispatch_queue_t _control, _callbacks;
    dispatch_source_t _watch;
    AudioQueueRef _input, _output;
    AudioQueueBufferRef _buffers[Buffers];
    // The callback gate is independent of playback: probes never allocate an output FIFO.
    NSMutableData *_play;
    BOOL _closed, _flushing;  // protected with _play by @synchronized(self)
}

- (NSString *)routeError {
    if (!_micUID) return matches(_out, _outUID, Phones) ? nil : @"无法确认所选实体耳机，请检查连接并刷新设备。";
    if (!matches(_mic, _micUID, Mic)) return @"所选实体麦克风不可用，请检查连接并刷新设备。";
    if (!_outUID) return nil;  // input-only probe: no cable or default output to check
    if (!matches(_out, _outUID, Cable)) return @"未找到所选 BlackHole 2ch 双声道虚拟线，请刷新设备。";
    if (!safeDefaults(_out)) return @"请将系统默认输出和提示音输出都设为实体设备，不要选择虚拟线或多输出设备。";
    return nil;
}

// Only _control stops/disposes queues. Never wait for a callback under the FIFO lock.
- (void)closeQueues {
    @synchronized (self) { _closed = YES; }
    if (_watch) { dispatch_source_cancel(_watch); _watch = nil; }
    dispatch_sync(_callbacks, ^{});
    if (_output) { AudioQueueStop(_output, true); AudioQueueDispose(_output, true); _output = NULL; }
    if (_input) { AudioQueueStop(_input, true); AudioQueueDispose(_input, true); _input = NULL; }
}

- (void)stop {
    @synchronized (self) { _closed = YES; }
    if (_control) dispatch_sync(_control, ^{ [self closeQueues]; });
}

- (void)abortWith:(NSString *)message {
    @synchronized (self) {
        if (_closed) return;
        _closed = YES;
        [self fail:message];
    }
    dispatch_async(_control, ^{ [self closeQueues]; });
}

- (BOOL)play:(const void *)pcm length:(int)length {
    if (!length) return NO;
    if (!pcm || length < 0 || length % 2) { [self abortWith:@"译音不是完整的 16 位 PCM 采样。"]; return NO; }
    NSUInteger count = MIN(length, MaxPlay);
    @synchronized (self) {
        if (_closed || !_play) return NO;
        BOOL truncated = _play.length + (NSUInteger)length > MaxPlay;
        if (_play.length + count > MaxPlay)
            [_play replaceBytesInRange:NSMakeRange(0, _play.length + count - MaxPlay) withBytes:NULL length:0];
        [_play appendBytes:(const uint8_t *)pcm + (length - count) length:count];
        return truncated;
    }
}

- (void)process:(AudioQueueRef)queue buffer:(AudioQueueBufferRef)buffer input:(BOOL)input {
    @synchronized (self) { if (_closed || (!input && _flushing)) return; }
    if (!boundTo(queue, input ? _micUID : _outUID)) {
        [self abortWith:@"音频设备已切换，已停止。请重新选择设备。"];
        return;
    }
    if (!input && (_micUID ? !safeDefaults(_out) : !matches(_out, _outUID, Phones))) {
        [self abortWith:@"输出路由已改变，已停止播放。请检查耳机和系统默认输出。"];
        return;
    }
    @synchronized (self) {
        if (_closed || (!input && _flushing)) return;
        if (input) {
            [self submit:buffer->mAudioData length:buffer->mAudioDataByteSize];
        } else {
            NSUInteger count = MIN(_play.length, (NSUInteger)OutBytes);
            memset(buffer->mAudioData, 0, OutBytes);
            if (count) {
                [_play getBytes:buffer->mAudioData length:count];
                [_play replaceBytesInRange:NSMakeRange(0, count) withBytes:NULL length:0];
            }
            buffer->mAudioDataByteSize = OutBytes;
        }
    }
    if (AudioQueueEnqueueBuffer(queue, buffer, 0, NULL)) [self abortWith:@"音频队列已失效，请重新开始。"];
}

- (BOOL)startOutput {
    if (!boundTo(_output, _outUID) || [self routeError]) return NO;
    for (int i = 0; i < Buffers; ++i) {
        memset(_buffers[i]->mAudioData, 0, OutBytes);
        _buffers[i]->mAudioDataByteSize = OutBytes;
        if (AudioQueueEnqueueBuffer(_output, _buffers[i], 0, NULL)) return NO;
    }
    @synchronized (self) {
        if (_closed) return NO;
        _flushing = NO;
    }
    return !AudioQueueStart(_output, NULL) && boundTo(_output, _outUID);
}

- (int)queuedBytes {
    @synchronized (self) {
        return (_closed || !_play) ? 0 : (int)_play.length;
    }
}

- (void)clear {
    @synchronized (self) {
        [_play setLength:0];
        if (_closed || !_play || _flushing) return;
        _flushing = YES;
    }
    dispatch_async(_control, ^{
        @autoreleasepool {
            if (!self->_output) return;
            dispatch_sync(self->_callbacks, ^{});
            OSStatus status = AudioQueueStop(self->_output, true); // also resets the queued hardware buffers
            dispatch_sync(self->_callbacks, ^{});
            if (status || ![self startOutput]) [self abortWith:@"无法重置播放设备，已停止。"];
        }
    });
}

- (NSString *)begin {
    NSString *problem = [self routeError]; // hardware may have changed during the permission prompt
    if (problem) return problem;
    __weak MBHardware *weak = self;
    if (_outUID) {
        _play = [NSMutableData dataWithCapacity:MaxPlay];
        if (AudioQueueNewOutputWithDispatchQueue(&_output, &pcm24, 0, _callbacks,
                ^(AudioQueueRef q, AudioQueueBufferRef b) {
                    @autoreleasepool { [weak process:q buffer:b input:NO]; }
                }) || !bindQueue(_output, _outUID)) return @"无法锁定所选播放设备。";
    }
    if (_micUID && (AudioQueueNewInputWithDispatchQueue(&_input, &pcm24, 0, _callbacks,
            ^(AudioQueueRef q, AudioQueueBufferRef b, __unused const AudioTimeStamp *time, __unused UInt32 packets,
              __unused const AudioStreamPacketDescription *descriptions) {
                @autoreleasepool { [weak process:q buffer:b input:YES]; }
            }) || !bindQueue(_input, _micUID))) return @"无法锁定所选实体麦克风。";
    for (int i = 0; i < Buffers; ++i) {
        if (_output && AudioQueueAllocateBuffer(_output, OutBytes, &_buffers[i])) return @"无法分配播放缓冲区。";
        if (_input) {
            AudioQueueBufferRef buffer = NULL;
            if (AudioQueueAllocateBuffer(_input, InBytes, &buffer) || AudioQueueEnqueueBuffer(_input, buffer, 0, NULL))
                return @"无法准备麦克风缓冲区。";
        }
    }
    if (_output && ![self startOutput]) return @"无法启动指定的播放设备，请检查输出设置。";
    problem = [self routeError];
    if (problem) return problem;
    if (_input && (!boundTo(_input, _micUID) || AudioQueueStart(_input, NULL) || !boundTo(_input, _micUID)))
        return @"无法启动所选实体麦克风，请检查连接和权限。";
    @synchronized (self) { if (_closed) return @"启动过程中音频路由已失效，请刷新设备。"; }
    _watch = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, _control);
    dispatch_source_set_timer(_watch, dispatch_time(DISPATCH_TIME_NOW, 100 * NSEC_PER_MSEC),
                              100 * NSEC_PER_MSEC, 10 * NSEC_PER_MSEC);
    dispatch_source_set_event_handler(_watch, ^{
        @autoreleasepool {
            MBHardware *source = weak;
            if (!source || (!source->_output && !source->_input)) return;
            NSString *error = [source routeError];
            if (error || (source->_output && !running(source->_output)) || (source->_input && !running(source->_input)))
                [source abortWith:error ?: @"音频设备已停止，请检查连接后重新开始。"];
        }
    });
    dispatch_resume(_watch);
    return nil;
}

- (NSString *)openMic:(NSString *)mic output:(NSString *)output cancelled:(MBCancelled)cancelled {
    _micUID = mic;
    _outUID = output;
    _mic = resolve(mic);
    _out = resolve(output);
    __block NSString *problem = [self routeError];
    if (!problem && mic && !cancelled()) problem = micPermission(cancelled);
    if (cancelled()) return @"已取消启动。";
    if (problem) return problem;
    _control = dispatch_queue_create("dev.yisheng.hardware.control", DISPATCH_QUEUE_SERIAL);
    _callbacks = dispatch_queue_create("dev.yisheng.hardware.audio", DISPATCH_QUEUE_SERIAL);
    dispatch_sync(_control, ^{
        problem = [self begin];
        if (problem) [self closeQueues];
    });
    return problem;
}
@end

void *MBStartHardware(const char *micUID, const char *outputUID, MBCancelled cancelled, char *error, int capacity) {
    @autoreleasepool {
        NSString *mic = micUID ? [NSString stringWithUTF8String:micUID] : nil;
        NSString *output = outputUID ? [NSString stringWithUTF8String:outputUID] : nil;
        if ((!micUID && !outputUID) || (micUID && !mic.length) || (outputUID && !output.length)) {
            MBSetError(error, capacity, @"请明确选择有效的音频设备。");
            return NULL;
        }
        MBHardware *source = [MBHardware new];
        NSString *problem = [source openMic:mic output:output cancelled:cancelled];
        if (problem) { MBSetError(error, capacity, problem); return NULL; }
        return (__bridge_retained void *)source;
    }
}

int MBPlay(void *handle, const void *pcm, int length) {
    @autoreleasepool { return [(__bridge MBHardware *)handle play:pcm length:length]; }
}

void MBClear(void *handle) {
    @autoreleasepool { [(__bridge MBHardware *)handle clear]; }
}

int MBQueuedBytes(void *handle) {
    @autoreleasepool { return [(__bridge MBHardware *)handle queuedBytes]; }
}
