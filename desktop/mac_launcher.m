#import <Foundation/Foundation.h>
#include <unistd.h>

// Resolve relative to the running application, including after Finder moves it.
int main(int argc, char **argv) {
    @autoreleasepool {
        NSString *root = NSBundle.mainBundle.resourcePath;
        if (!root) return 125;
        NSString *python = [root stringByAppendingPathComponent:@"runtime/bin/python3.12"];
        NSString *script = [root stringByAppendingPathComponent:@"app/desktop_entry.py"];
        const char *option = argc == 2 && !strcmp(argv[1], "--self-test") ? argv[1] : NULL;
        execl(python.fileSystemRepresentation, python.fileSystemRepresentation,
              "-I", "-B", script.fileSystemRepresentation, option, (char *)NULL);
        perror("OCR2EPUB");
        return 125;
    }
}
