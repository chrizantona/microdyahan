// Display renderer for the Mac bot. JSON on stdin, transparent PNG on stdout.
#import <AppKit/AppKit.h>
#import <ImageIO/ImageIO.h>
#import <CoreImage/CoreImage.h>
#define box NSMakeRect
static NSColor *gray(CGFloat w,CGFloat a) { return [NSColor colorWithWhite:w alpha:a]; }
static NSFont *font(CGFloat size,CGFloat weight) {return [NSFont systemFontOfSize:size weight:weight];}
static NSBezierPath *path(NSRect r, CGFloat radius) {
    return [NSBezierPath bezierPathWithRoundedRect:r xRadius:radius yRadius:radius];
}
static void fill(NSRect r,CGFloat radius, NSColor *color) {
    [color setFill]; [path(r,radius) fill];
}
static void gradient(NSRect r, NSColor *a, NSColor *b) {
    [[[NSGradient alloc] initWithStartingColor:a endingColor:b] drawInRect:r angle:90];
}
static void draw(NSImage *image,NSRect r) {
    [image drawInRect:r fromRect:NSZeroRect operation:NSCompositingOperationSourceOver fraction:1 respectFlipped:YES hints:nil];
}
static void text(NSString *s,NSRect r,NSFont *f, NSColor *c, BOOL center, BOOL wrap) {
    NSMutableParagraphStyle *style=[NSMutableParagraphStyle new];
    style.alignment=center?NSTextAlignmentCenter:NSTextAlignmentLeft;
    style.lineBreakMode=wrap?NSLineBreakByWordWrapping:NSLineBreakByTruncatingTail;
    [s drawWithRect:r options:NSStringDrawingUsesLineFragmentOrigin|NSStringDrawingTruncatesLastVisibleLine
         attributes:@{NSFontAttributeName:f,NSForegroundColorAttributeName:c,NSParagraphStyleAttributeName:style}];
}
static CGFloat height(NSString *s, NSFont *f) {
    return ceil([s boundingRectWithSize:NSMakeSize(116,1000) options:NSStringDrawingUsesLineFragmentOrigin attributes:@{NSFontAttributeName:f}].size.height);
}
static NSImage *photo(id encoded) {
    if (![encoded isKindOfClass:NSString.class]) return nil;
    NSData *data=[[NSData alloc] initWithBase64EncodedString:encoded options:0];
    CGImageSourceRef src=CGImageSourceCreateWithData((__bridge CFDataRef)data,NULL);
    if (!src) return nil;
    NSDictionary *options=@{(__bridge NSString *)kCGImageSourceCreateThumbnailFromImageAlways:@YES,
                            (__bridge NSString *)kCGImageSourceCreateThumbnailWithTransform:@YES,
                            (__bridge NSString *)kCGImageSourceThumbnailMaxPixelSize:@520};
    CGImageRef pic=CGImageSourceCreateThumbnailAtIndex(src,0,(__bridge CFDictionaryRef)options);
    CFRelease(src);
    if (!pic) return nil;
    NSImage *im=[[NSImage alloc] initWithCGImage:pic size:NSZeroSize];
    CGImageRelease(pic);
    return im;
}
static void display(NSDictionary *song, NSImage *skin) {
    [path(box(43.7,51,648.6,304.4),46) addClip];
    draw(skin,box(0,0,736,414));
    NSRect screen=box(79.5,89.5,309.5,227.4);
    fill(screen,3,gray(.11,1));
    [path(screen,3) addClip];
    NSImage *album=photo(song[@"cover"]);
    if (album) {
        CIImage *ci=[CIImage imageWithCGImage:[album CGImageForProposedRect:NULL context:nil hints:nil]];
        CIImage *bg=[[ci imageByClampingToExtent] imageByApplyingFilter:@"CIGaussianBlur" withInputParameters:@{kCIInputRadiusKey:@(MAX(ci.extent.size.width,ci.extent.size.height)*.12)}];
        CIContext *ctx=[CIContext contextWithOptions:@{kCIContextUseSoftwareRenderer:@YES}];
        CGImageRef cg=[ctx createCGImage:bg fromRect:ci.extent];
        if (cg) {
            draw([[NSImage alloc] initWithCGImage:cg size:NSZeroSize],screen);
            CGImageRelease(cg);
        }
    }
    gradient(screen,gray(.19,.36),gray(.035,.74));
    gradient(screen,gray(1,.15),gray(1,0));
    NSRect cover=box(90,107,164,164);
    fill(NSInsetRect(cover,-1.6,-1.6),7,gray(1,.78));
    [NSGraphicsContext saveGraphicsState];
    [path(cover,6) addClip];
    if (album) {
        CGFloat scale=164/MIN(album.size.width,album.size.height);
        CGFloat w=album.size.width*scale,h=album.size.height*scale;
        draw(album,box(NSMidX(cover)-w/2,NSMidY(cover)-h/2,w,h));
    } else {
        gradient(cover,gray(.34,1),gray(.12,1));
        text(@"♫",box(90,135,164,106),font(80,0),NSColor.whiteColor,YES,NO);
    }
    [NSGraphicsContext restoreGraphicsState];
    NSString *title=song[@"title"],*artist=song[@"artist"];
    NSFont *artistFont=font(18,NSFontWeightMedium),*titleFont;
    CGFloat ah=MIN(45,height(artist,artistFont)),th=0;
    for(int size=25;size>=17;size--) {
        titleFont=font(size,NSFontWeightBold);
        th=height(title,titleFont);
        BOOL fits=YES;
        for(NSString *word in [title componentsSeparatedByString:@" "]) {
            if([word sizeWithAttributes:@{NSFontAttributeName:titleFont}].width>116) fits=NO;
        }
        if(th+ah<=151 && fits) break;
    }
    th=MIN(th,151-ah);
    CGFloat y=round(189-(th+8+ah)/2);
    text(title,box(264,y,116,th+1),titleFont,NSColor.whiteColor,NO,YES);
    text(artist,box(264,y+th+6,116,ah+2),artistFont,gray(.95,.96),NO,YES);
    BOOL wide=[song[@"time"] length]>5 || [song[@"duration"] length]>5;
    CGFloat field=wide?76:52;
    NSFont *clockFont=[NSFont monospacedDigitSystemFontOfSize:wide?14:16 weight:NSFontWeightSemibold];
    text(song[@"time"],box(85,284,field,24),clockFont,NSColor.whiteColor,YES,NO);
    text(song[@"duration"],box(384-field,284,field,24),clockFont,NSColor.whiteColor,YES,NO);
    NSRect bar=box(85+field,288,299-2*field,13);
    fill(bar,3,gray(0,.43));
    bar.size.width=MAX(2,bar.size.width*MIN(MAX([song[@"fraction"] doubleValue],0),1));
    fill(bar,3,gray(.98,.99));
    if([song[@"status"] length]) {
        fill(box(96,113,64,23),5,gray(0,.75));
        text(song[@"status"],box(96,116,64,20),font(13,NSFontWeightBold),NSColor.whiteColor,YES,NO);
    }
}
int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if(argc!=2) return 1;
        NSDictionary *song=[NSJSONSerialization JSONObjectWithData:[NSFileHandle.fileHandleWithStandardInput readDataToEndOfFile] options:0 error:NULL];
        NSImage *skin=[[NSImage alloc] initWithContentsOfFile:[NSString stringWithUTF8String:argv[1]]];
        if(!skin || !song) return 1;
        NSBitmapImageRep *bitmap=[[NSBitmapImageRep alloc] initWithBitmapDataPlanes:NULL pixelsWide:1304 pixelsHigh:620 bitsPerSample:8 samplesPerPixel:4 hasAlpha:YES isPlanar:NO colorSpaceName:NSDeviceRGBColorSpace bytesPerRow:0 bitsPerPixel:0];
        NSGraphicsContext *ctx=[NSGraphicsContext graphicsContextWithBitmapImageRep:bitmap];
        CGContextRef c=ctx.CGContext;
        CGContextScaleCTM(c,2,2);
        CGContextTranslateCTM(c,-42,358);
        CGContextScaleCTM(c,1,-1);
        NSGraphicsContext.currentContext=[NSGraphicsContext graphicsContextWithCGContext:c flipped:YES];
        NSGraphicsContext.currentContext.imageInterpolation=NSImageInterpolationHigh;
        display(song,skin);
        NSGraphicsContext.currentContext=nil;
        NSData *png=[bitmap representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
        [NSFileHandle.fileHandleWithStandardOutput writeData:png];
        return png.length?0:1;
    }
}
