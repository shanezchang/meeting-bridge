#import "Bridge.h"
#import <AppKit/AppKit.h>
#import <AVFoundation/AVFoundation.h>
#import <CoreMedia/CoreMedia.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>
#import <dispatch/dispatch.h>
#include <unistd.h>

static NSString *const MBMissingApp = @"所选应用已退出或不可回采，请重新选择会议应用。";
static NSString *const MBPermission = @"请在系统设置的「隐私与安全性 → 屏幕与系统音频录制」中允许 Duologue，重启 Duologue 后重试。";

static NSString *MBAppBundle(NSRunningApplication *app) {
    if (app.processIdentifier <= 0 || app.processIdentifier == getpid() ||
        app.activationPolicy != NSApplicationActivationPolicyRegular ||
        !app.finishedLaunching || app.terminated) return nil;
    return app.bundleIdentifier;
}

char *MBApplications(void) {
    @autoreleasepool {
        // NSWorkspace provides a thread-safe snapshot without asking for capture access.
        NSMutableArray *apps = [NSMutableArray array];
        for (NSRunningApplication *app in NSWorkspace.sharedWorkspace.runningApplications) {
            NSString *bundle = MBAppBundle(app);
            if (!bundle.length) continue;
            NSString *name = app.localizedName;
            [apps addObject:@[@(app.processIdentifier), bundle, name.length ? name : bundle]];
        }
        return MBJSON(apps);
    }
}

static NSString *MBStreamError(NSError *error) {
    if ([error.domain isEqualToString:SCStreamErrorDomain]) {
        switch (error.code) {
            case SCStreamErrorUserDeclined: return MBPermission;
            case SCStreamErrorNoCaptureSource:
            case SCStreamErrorFailedNoMatchingApplicationContext: return MBMissingApp;
            case SCStreamErrorUserStopped: return @"已在系统中停止应用音频回采。";
        }
    }
    return @"所选应用音频回采失败，请检查应用和系统录制权限后重试。";
}

@interface MBAppCapture : MBSource <SCStreamOutput, SCStreamDelegate>
@end

@implementation MBAppCapture {
    SCStream *_stream;
    dispatch_semaphore_t _starting;
    NSString *_failure;
    // Only the serial audio callback queue touches the resampler and its buffers.
    AVAudioConverter *_converter;
    AVAudioPCMBuffer *_input, *_output;
}

// Start completion and delegate errors may race, including after a timeout.
- (BOOL)report:(SCStream *)stream failure:(NSString *)message {
    @synchronized (self) {
        if (!_stream || stream != _stream) return NO;
        if (message && !_failure) {
            _failure = message;
            [self fail:message];
        }
        if (_starting) dispatch_semaphore_signal(_starting);
        return YES;
    }
}

- (NSString *)startPID:(int)pid bundle:(NSString *)bundle cancelled:(MBCancelled)cancelled {
    if (NSThread.isMainThread) return @"请从后台线程启动应用音频回采。";
    if (pid <= 0 || !bundle.length) return MBMissingApp;
    NSRunningApplication *app = [NSRunningApplication runningApplicationWithProcessIdentifier:pid];
    if (![MBAppBundle(app) isEqualToString:bundle]) return MBMissingApp;

    // This is the first operation that may prompt. A late result cannot start a stream.
    if (cancelled()) return @"已取消启动。";
    dispatch_semaphore_t fetched = dispatch_semaphore_create(0);
    __block SCShareableContent *content = nil;
    __block NSError *queryError = nil;
    [SCShareableContent getShareableContentExcludingDesktopWindows:YES onScreenWindowsOnly:YES
        completionHandler:^(SCShareableContent *result, NSError *error) {
            content = result;
            queryError = error;
            dispatch_semaphore_signal(fetched);
        }];
    if (!MBWaitForStart(fetched, 60000, cancelled))
        return cancelled() ? @"已取消启动。" : [@"获取可回采应用超时。" stringByAppendingString:MBPermission];
    if (queryError || !content) return MBStreamError(queryError);

    SCRunningApplication *selected = nil;
    for (SCRunningApplication *candidate in content.applications) {
        if (candidate.processID == pid && [candidate.bundleIdentifier isEqualToString:bundle]) {
            selected = candidate;
            break;
        }
    }
    if (!selected || app.terminated) return MBMissingApp;
    SCDisplay *display = content.displays.firstObject;
    if (!display) return @"系统没有可用显示器，无法回采所选应用。";
    SCContentFilter *filter = [[SCContentFilter alloc] initWithDisplay:display
        includingApplications:@[selected] exceptingWindows:@[]];
    if (!filter) return MBMissingApp;

    SCStreamConfiguration *config = [SCStreamConfiguration new];
    config.capturesAudio = YES;
    config.excludesCurrentProcessAudio = YES;
    config.sampleRate = 48000;
    config.channelCount = 1;
    SCStream *stream = [[SCStream alloc] initWithFilter:filter configuration:config delegate:self];
    dispatch_queue_t queue = dispatch_queue_create("meeting-bridge.app-audio", DISPATCH_QUEUE_SERIAL);
    NSError *error = nil;
    if (cancelled()) return @"已取消启动。";
    if (app.terminated) return MBMissingApp;
    if (![stream addStreamOutput:self type:SCStreamOutputTypeAudio sampleHandlerQueue:queue error:&error])
        return MBStreamError(error);

    dispatch_semaphore_t started = dispatch_semaphore_create(0);
    @synchronized (self) {
        _stream = stream;
        _starting = started;
    }
    __weak MBAppCapture *weakSelf = self;
    __weak SCStream *weakStream = stream;
    [stream startCaptureWithCompletionHandler:^(NSError *failure) {
        SCStream *current = weakStream;
        NSString *message = failure ? MBStreamError(failure) : nil;
        // A stop issued while startup was pending may have been rejected by SCK.
        if (![weakSelf report:current failure:message] && !failure)
            [current stopCaptureWithCompletionHandler:nil];
    }];
    if (!MBWaitForStart(started, 4000, cancelled))
        return cancelled() ? @"已取消启动。" : [@"启动应用音频回采超时。" stringByAppendingString:MBPermission];
    @synchronized (self) {
        _starting = nil;
        return app.terminated ? MBMissingApp : _failure;
    }
}

- (void)stream:(SCStream *)stream didStopWithError:(NSError *)error {
    [self report:stream failure:MBStreamError(error)];
}

- (void)stop {
    SCStream *stream;
    @synchronized (self) {
        stream = _stream;
        _stream = nil; // Close the submission gate before detaching the output.
    }
    if (!stream) return;
    [stream removeStreamOutput:self type:SCStreamOutputTypeAudio error:NULL];
    dispatch_semaphore_t stopped = dispatch_semaphore_create(0);
    [stream stopCaptureWithCompletionHandler:^(NSError *error) { dispatch_semaphore_signal(stopped); }];
    if (!NSThread.isMainThread)
        dispatch_semaphore_wait(stopped, dispatch_time(DISPATCH_TIME_NOW, 500 * NSEC_PER_MSEC));
}

- (BOOL)convert:(CMSampleBufferRef)sample from:(SCStream *)stream {
    CMItemCount frames = CMSampleBufferGetNumSamples(sample);
    if (!frames) return YES;
    CMAudioFormatDescriptionRef desc = CMSampleBufferGetFormatDescription(sample);
    const AudioStreamBasicDescription *asbd = desc ? CMAudioFormatDescriptionGetStreamBasicDescription(desc) : NULL;
    if (!asbd || asbd->mFormatID != kAudioFormatLinearPCM || asbd->mFramesPerPacket != 1 ||
        !asbd->mChannelsPerFrame || asbd->mChannelsPerFrame > 2 ||
        !(asbd->mSampleRate >= 8000 && asbd->mSampleRate <= 192000) || frames < 0 || frames > asbd->mSampleRate)
        return NO;

    // Preserve filter history across callbacks. Core Media copies either planar or
    // interleaved PCM into its matching layout; native Int16 is little-endian on arm64.
    AVAudioFormat *format = [[AVAudioFormat alloc] initWithStreamDescription:asbd];
    if (!format) return NO;
    if (![format isEqual:_converter.inputFormat]) {
        AVAudioFormat *mono = [[AVAudioFormat alloc] initWithCommonFormat:AVAudioPCMFormatInt16
            sampleRate:24000 channels:1 interleaved:YES];
        _converter = [[AVAudioConverter alloc] initFromFormat:format toFormat:mono];
        if (!_converter) return NO;
        if (format.channelCount > 1) _converter.downmix = YES;
        _input = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:4096];
        _output = [[AVAudioPCMBuffer alloc] initWithPCMFormat:mono frameCapacity:1024];
        if (!_input || !_output) return NO;
    }

    // Each packet is one frame. Exhausting this sample is not end-of-stream.
    __block int32_t offset = 0;
    __block BOOL copyFailed = NO;
    AVAudioPCMBuffer *input = _input;
    AVAudioConverterInputBlock supply = ^AVAudioBuffer *(AVAudioPacketCount requested,
                                                        AVAudioConverterInputStatus *status) {
        *status = AVAudioConverterInputStatus_NoDataNow;
        AVAudioFrameCount count = MIN(MIN(requested, input.frameCapacity), (AVAudioFrameCount)(frames - offset));
        if (!count) return nil;
        input.frameLength = count;
        if (CMSampleBufferCopyPCMDataIntoAudioBufferList(sample, offset, count, input.mutableAudioBufferList)) {
            copyFailed = YES;
            return nil;
        }
        offset += count;
        *status = AVAudioConverterInputStatus_HaveData;
        return input;
    };
    while (offset < frames) {
        int32_t previous = offset;
        _output.frameLength = 0;
        AVAudioConverterOutputStatus result = [_converter convertToBuffer:_output error:NULL
            withInputFromBlock:supply];
        if (copyFailed || offset == previous) return NO;
        if (result != AVAudioConverterOutputStatus_HaveData && result != AVAudioConverterOutputStatus_InputRanDry)
            return NO;
        @synchronized (self) {
            if (stream != _stream || _failure) return YES;
            size_t bytes = _output.frameLength * sizeof(int16_t);
            if (bytes) [self submit:_output.int16ChannelData[0] length:bytes];
        }
    }
    return YES;
}

- (void)stream:(SCStream *)stream didOutputSampleBuffer:(CMSampleBufferRef)sample ofType:(SCStreamOutputType)type {
    if (type != SCStreamOutputTypeAudio || !sample || !CMSampleBufferIsValid(sample) ||
        !CMSampleBufferDataIsReady(sample)) return;
    @autoreleasepool {
        @synchronized (self) {
            if (stream != _stream || _failure) return;
        }
        if (![self convert:sample from:stream]) {
            [self report:stream failure:@"无法转换所选应用的音频格式，已停止回采。"];
            dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ [self stop]; });
        }
    }
}
@end

void *MBStartCapture(int pid, const char *bundleID, MBCancelled cancelled, char *error, int capacity) {
    @autoreleasepool {
        MBAppCapture *source = [MBAppCapture new];
        NSString *bundle = bundleID ? [NSString stringWithUTF8String:bundleID] : nil;
        NSString *failure = [source startPID:pid bundle:bundle cancelled:cancelled];
        if (failure) {
            [source stop];
            MBSetError(error, capacity, failure);
            return NULL;
        }
        return (__bridge_retained void *)source;
    }
}
