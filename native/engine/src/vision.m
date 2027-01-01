// The request is synchronous. The pixel buffer remains borrowed until we return.
#import <Vision/Vision.h>
#include <string.h>

char *vision_read(const unsigned char *gray, int width, int height, const char *locale, int withBoxes) {
    @autoreleasepool {
        CGColorSpaceRef color = CGColorSpaceCreateDeviceGray();
        CGDataProviderRef data = CGDataProviderCreateWithData(NULL, gray, (size_t)width*height, NULL);
        CGImageRef image = CGImageCreate(width,height,8,8,width,color,(CGBitmapInfo)kCGImageAlphaNone,data,NULL,false,kCGRenderingIntentDefault);
        CGDataProviderRelease(data);
        CGColorSpaceRelease(color);
        if (!image) return NULL;
        VNImageRequestHandler *handler = [[VNImageRequestHandler alloc] initWithCGImage:image options:@{}];
        CGImageRelease(image);
        VNRecognizeTextRequest *request = [VNRecognizeTextRequest new];
        request.recognitionLevel = VNRequestTextRecognitionLevelAccurate;
        request.usesLanguageCorrection = YES;
        NSString *lang = [NSString stringWithUTF8String:locale];
        request.recognitionLanguages = [lang isEqualToString:@"en"] ? @[@"en-US"] : @[lang,@"en-US"];
        NSError *failure = nil;
        if (![handler performRequests:@[request] error:&failure]) {
            fprintf(stderr,"Vision: %s\n",failure.localizedDescription.UTF8String);
            return NULL;
        }
        NSMutableArray *lines = [NSMutableArray new];
        for (VNRecognizedTextObservation *region in request.results) {
            VNRecognizedText *best = [region topCandidates:1].firstObject;
            if (!best) continue;
            if (withBoxes) {
                // NSRange counts UTF-16 units. Never split surrogate pairs or
                // combining sequences. Return page coordinates, not text offsets.
                NSString *text = best.string;
                [text enumerateSubstringsInRange:NSMakeRange(0, text.length)
                    options:NSStringEnumerationByComposedCharacterSequences
                    usingBlock:^(NSString *part, NSRange range, NSRange enclosing, BOOL *stop) {
                        (void)enclosing; (void)stop;
                        VNRectangleObservation *box = [best boundingBoxForRange:range error:NULL];
                        if (!box) return;
                        CGRect b = box.boundingBox;
                        [lines addObject:@[part,@(b.origin.x),@(1-CGRectGetMaxY(b)),@(b.size.width),@(b.size.height),@(best.confidence)]];
                    }];
                continue;
            }
            CGRect b = region.boundingBox;
            [lines addObject:@[best.string,@(b.origin.x),@(1-CGRectGetMaxY(b)),@(b.size.width),@(b.size.height),@(best.confidence)]];
        }
        NSData *json = [NSJSONSerialization dataWithJSONObject:lines options:0 error:NULL];
        return json ? strndup(json.bytes,json.length) : NULL;
    }
}
