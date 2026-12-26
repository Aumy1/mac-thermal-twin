// Thermal Checkup for macOS. A native window, sidebar, toolbar, sheet and menus around the
// project's reports and 3D view. The Python backend runs as a child process on this Mac only.
#import <Cocoa/Cocoa.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#import <WebKit/WebKit.h>

static const CGFloat PanelWidth = 276;

typedef NS_ENUM(NSInteger, Kind) { KindHeader, KindNow, KindTwin, KindCompare, KindBattery, KindLive, KindRun };

@interface Row : NSObject
@property Kind kind;
@property NSInteger runID;
@property(copy) NSString *title, *detail, *symbol;
@end
@implementation Row
+ (Row *)kind:(Kind)k title:(NSString *)t detail:(NSString *)d symbol:(NSString *)s {
    Row *r = [Row new];
    r.kind = k; r.title = t; r.detail = d; r.symbol = s;
    return r;
}
@end

static NSString *TimeText(double seconds) {
    if (seconds < 90) return @"about 1 minute";
    if (seconds < 5400) return [NSString stringWithFormat:@"about %.0f minutes", seconds / 60];
    return [NSString stringWithFormat:@"about %.1f hours", seconds / 3600];
}

#pragma mark - Liquid Glass

// The newest AppKit features are looked up at run time, so one source builds and runs on older
// versions of macOS too. Standard parts (sidebar, toolbar, sheets, menus) need none of this.
static void SetIfAvailable(id object, NSString *key, id value) {
    NSString *setter = [NSString stringWithFormat:@"set%@%@:", [key substringToIndex:1].uppercaseString, [key substringFromIndex:1]];
    if ([object respondsToSelector:NSSelectorFromString(setter)]) [object setValue:value forKey:key];
}
static NSView *GlassView(NSView *content, CGFloat radius) {
    content.translatesAutoresizingMaskIntoConstraints = NO;
    Class glass = NSClassFromString(@"NSGlassEffectView");
    if (glass) {
        NSView *g = [glass new];
        [g setValue:@(radius) forKey:@"cornerRadius"];
        [g setValue:content forKey:@"contentView"];
        return g;
    }
    NSVisualEffectView *v = [NSVisualEffectView new];
    v.material = NSVisualEffectMaterialHUDWindow; v.blendingMode = NSVisualEffectBlendingModeWithinWindow; v.state = NSVisualEffectStateActive;
    v.wantsLayer = YES; v.layer.cornerRadius = radius; v.layer.masksToBounds = YES;
    [v addSubview:content];
    [NSLayoutConstraint activateConstraints:@[
        [content.topAnchor constraintEqualToAnchor:v.topAnchor], [content.bottomAnchor constraintEqualToAnchor:v.bottomAnchor],
        [content.leadingAnchor constraintEqualToAnchor:v.leadingAnchor], [content.trailingAnchor constraintEqualToAnchor:v.trailingAnchor]]];
    return v;
}

// Reports how much of the page sits under the glass sidebar and toolbar.
@interface FlippedClip : NSClipView
@end
@implementation FlippedClip
- (BOOL)isFlipped { return YES; }
@end

@interface PageHolder : NSView
@property(copy) void (^insetsChanged)(void);
@end
@implementation PageHolder
- (void)layout { [super layout]; if (self.insetsChanged) self.insetsChanged(); }
@end

#pragma mark - Inspector

// Native controls for the 3D page. The page sends its state; the controls send commands back.
@interface Inspector : NSViewController
@property(copy) void (^send)(NSString *name, id value);
- (void)update:(NSDictionary *)state;
@end

@implementation Inspector {
    NSPopUpButton *_source, *_contact, *_model;
    NSTextField *_wattsName, *_die, *_measured, *_difference, *_case, *_watts, *_power, *_note;
    NSSlider *_slider;
    NSButton *_load;
    NSSwitch *_flow;
    NSArray<NSButton *> *_tims;
    NSArray *_timKeys, *_sourceKeys;
    NSView *_sandbox, *_replay, *_measuredRows;
}
static NSTextField *Text(NSString *s, NSFontTextStyle style, NSColor *color) {
    NSTextField *t = [NSTextField labelWithString:s];
    t.font = [NSFont preferredFontForTextStyle:style options:@{}];
    t.textColor = color ?: NSColor.labelColor;
    return t;
}
static NSTextField *Value(void) {
    NSTextField *t = [NSTextField labelWithString:@"–"];
    t.font = [NSFont monospacedDigitSystemFontOfSize:NSFont.systemFontSize weight:NSFontWeightRegular];
    t.alignment = NSTextAlignmentRight;
    return t;
}
static NSStackView *Column(NSArray *views, CGFloat gap) {
    NSStackView *s = [NSStackView stackViewWithViews:views];
    s.orientation = NSUserInterfaceLayoutOrientationVertical; s.alignment = NSLayoutAttributeLeading; s.spacing = gap;
    return s;
}
static NSView *Pair(NSString *name, NSTextField *value) {
    NSStackView *s = [NSStackView stackViewWithViews:@[[NSTextField labelWithString:name], [NSView new], value]];
    s.distribution = NSStackViewDistributionFill;
    return s;
}
- (void)loadView {
    _source = [self popup:@[] action:@selector(sourceChanged:) label:@"Source"];
    _die = [NSTextField labelWithString:@"–"];
    _die.font = [NSFont monospacedDigitSystemFontOfSize:34 weight:NSFontWeightSemibold];
    _measured = Value(); _difference = Value(); _case = Value(); _watts = Value(); _power = Value();
    _measuredRows = Column(@[Pair(@"Measured Chip", _measured), Pair(@"Difference", _difference)], 6);
    NSStackView *watts = (NSStackView *)Pair(@"Chip Power", _watts);
    _wattsName = watts.arrangedSubviews.firstObject;
    NSView *numbers = Column(@[_measuredRows, Pair(@"Case, Hottest Point", _case), watts], 6);

    _slider = [NSSlider sliderWithValue:10 minValue:1 maxValue:25 target:self action:@selector(powerChanged:)];
    _slider.accessibilityLabel = @"Load power in watts";
    _load = [NSButton buttonWithTitle:@"Turn Load Off" target:self action:@selector(loadPressed:)];
    _contact = [self popup:@[@"Touching the Case", @"Air Gap"] action:@selector(contactChanged:) label:@"Under the chip"];
    _sandbox = Column(@[Pair(@"Load Power", _power), _slider, _load, [self heading:@"Under the Chip"], _contact], 8);
    _model = [self popup:@[@"Fitted to This Mac", @"Textbook Values"] action:@selector(modelChanged:) label:@"Model"];
    _replay = Column(@[[self heading:@"Model"], _model], 8);

    NSMutableArray *radios = [NSMutableArray array];
    for (NSInteger i = 0; i < 3; i++) {
        NSButton *b = [NSButton radioButtonWithTitle:@"–" target:self action:@selector(timChanged:)];
        b.tag = i;
        [radios addObject:b];
    }
    _tims = radios;
    NSView *materials = Column([@[[self heading:@"Thermal Material"]] arrayByAddingObjectsFromArray:radios], 8);
    _note = Text(@"", NSFontTextStyleSubheadline, NSColor.secondaryLabelColor);
    _flow = [NSSwitch new];
    _flow.target = self; _flow.action = @selector(flowChanged:); _flow.accessibilityLabel = @"Show heat path";
    NSStackView *flow = [NSStackView stackViewWithViews:@[[NSTextField labelWithString:@"Show Heat Path"], [NSView new], _flow]];
    NSTextField *about = [NSTextField wrappingLabelWithString:@"Layers are drawn thicker than they are. Temperatures are solved at true thickness. The board, batteries and keyboard are not simulated."];
    about.font = _note.font; about.textColor = NSColor.secondaryLabelColor;
    about.preferredMaxLayoutWidth = 220;

    NSArray *parts = @[_source, Column(@[_die, Text(@"Simulated chip temperature", NSFontTextStyleSubheadline, NSColor.secondaryLabelColor)], 0),
                       numbers, _sandbox, _replay, Column(@[materials, _note], 8), flow, about];
    NSStackView *all = Column(parts, 20);
    all.edgeInsets = NSEdgeInsetsMake(18, 18, 20, 18);
    all.translatesAutoresizingMaskIntoConstraints = NO;
    NSScrollView *scroll = [NSScrollView new];
    scroll.drawsBackground = NO; scroll.hasVerticalScroller = YES;
    NSClipView *clip = [FlippedClip new];
    clip.drawsBackground = NO;
    scroll.contentView = clip;
    scroll.documentView = all;
    [NSLayoutConstraint activateConstraints:@[[all.widthAnchor constraintEqualToAnchor:clip.widthAnchor], [all.topAnchor constraintEqualToAnchor:clip.topAnchor], [all.leadingAnchor constraintEqualToAnchor:clip.leadingAnchor]]];
    for (NSView *v in parts) [self stretch:v to:all inset:36];
    self.view = scroll;
}
- (void)stretch:(NSView *)v to:(NSView *)outer inset:(CGFloat)inset {
    [v.widthAnchor constraintEqualToAnchor:outer.widthAnchor constant:-inset].active = YES;
    if ([v isKindOfClass:NSStackView.class] && ((NSStackView *)v).orientation == NSUserInterfaceLayoutOrientationVertical)
        for (NSView *k in ((NSStackView *)v).arrangedSubviews)
            if (k != _load && ![k isKindOfClass:NSTextField.class]) [self stretch:k to:v inset:0];
}
- (NSTextField *)heading:(NSString *)s { return Text(s, NSFontTextStyleHeadline, nil); }
- (NSPopUpButton *)popup:(NSArray *)titles action:(SEL)a label:(NSString *)label {
    NSPopUpButton *p = [NSPopUpButton new];
    [p addItemsWithTitles:titles];
    p.target = self; p.action = a; p.accessibilityLabel = label;
    return p;
}
- (void)sourceChanged:(id)s { NSInteger i = _source.indexOfSelectedItem; if (i >= 0 && i < (NSInteger)_sourceKeys.count) self.send(@"source", _sourceKeys[i]); }
- (void)powerChanged:(id)s { _power.stringValue = [NSString stringWithFormat:@"%.0f W", _slider.doubleValue]; self.send(@"power", @(round(_slider.doubleValue))); }
- (void)loadPressed:(id)s { self.send(@"load", @(_load.tag == 0)); }
- (void)contactChanged:(id)s { self.send(@"which", _contact.indexOfSelectedItem ? @"gap" : @"assumed"); }
- (void)modelChanged:(id)s { self.send(@"which", _model.indexOfSelectedItem ? @"assumed" : @"fitted"); }
- (void)timChanged:(NSButton *)b { if (b.tag < (NSInteger)_timKeys.count) self.send(@"tim", _timKeys[b.tag]); }
- (void)flowChanged:(id)s { self.send(@"flow", @(_flow.state == NSControlStateValueOn)); }

static NSString *Degrees(id v) { return [v isKindOfClass:NSNumber.class] ? [NSString stringWithFormat:@"%.1f °C", [v doubleValue]] : @"–"; }
- (void)update:(NSDictionary *)s {
    (void)self.view;
    NSString *mode = s[@"mode"];
    BOOL sandbox = [mode isEqual:@"sandbox"], replay = [mode isEqual:@"replay"], now = [mode isEqual:@"now"];
    NSMutableArray *keys = [NSMutableArray array], *names = [NSMutableArray array];
    for (NSArray *pair in s[@"sources"]) { [keys addObject:pair.firstObject]; [names addObject:pair.lastObject]; }
    if (![keys isEqual:_sourceKeys]) {
        _sourceKeys = keys;
        [_source removeAllItems];
        for (NSString *n in names) [_source.menu addItemWithTitle:n action:nil keyEquivalent:@""];  // titles may repeat
    }
    NSUInteger at = [keys indexOfObject:s[@"source"]];
    if (at != NSNotFound) [_source selectItemAtIndex:at];
    _die.stringValue = Degrees(s[@"die"]);
    _measuredRows.hidden = sandbox; _sandbox.hidden = !sandbox; _replay.hidden = !(replay || now);
    _wattsName.stringValue = now ? @"Chip Power, Estimated" : @"Chip Power";
    _measured.stringValue = Degrees(s[@"measured"]);
    _difference.stringValue = [s[@"measured"] isKindOfClass:NSNumber.class] ? [NSString stringWithFormat:@"%+.1f °C", [s[@"die"] doubleValue] - [s[@"measured"] doubleValue]] : @"–";
    _case.stringValue = Degrees(s[@"caseMax"]);
    _watts.stringValue = [NSString stringWithFormat:@"%.1f W", [s[@"watts"] doubleValue]];
    if (!(NSEvent.pressedMouseButtons & 1)) _slider.doubleValue = [s[@"power"] doubleValue];
    _power.stringValue = [NSString stringWithFormat:@"%.0f W", _slider.doubleValue];
    BOOL on = [s[@"load"] boolValue];
    _load.title = on ? @"Turn Load Off" : @"Turn Load On"; _load.tag = on;
    [_contact selectItemAtIndex:[s[@"which"] isEqual:@"gap"] ? 1 : 0];
    [_model selectItemAtIndex:[s[@"which"] isEqual:@"fitted"] ? 0 : 1];
    _model.enabled = [s[@"fitted"] boolValue];
    _model.toolTip = _model.enabled ? nil : @"Run a Baseline or Steady test to fit the model to this Mac.";
    NSArray *tims = s[@"tims"];
    _timKeys = [tims valueForKey:@"key"];
    [tims enumerateObjectsUsingBlock:^(NSDictionary *t, NSUInteger i, BOOL *) {
        if (i >= self->_tims.count) return;
        self->_tims[i].title = [NSString stringWithFormat:@"%@, %@", t[@"name"], Degrees(t[@"settled"])];
        self->_tims[i].state = [t[@"key"] isEqual:s[@"tim"]] ? NSControlStateValueOn : NSControlStateValueOff;
    }];
    _note.stringValue = [NSString stringWithFormat:@"Settled temperature at %.1f W", [s[@"at"] doubleValue]];
    _flow.state = [s[@"flow"] boolValue] ? NSControlStateValueOn : NSControlStateValueOff;
}
@end

#pragma mark - Backend

@interface Backend : NSObject
@property(readonly) NSURL *base;
@property(copy) void (^exited)(void);
- (void)startWithData:(NSString *)db ready:(void (^)(NSString *error))ready;
- (void)call:(NSString *)path body:(NSDictionary *)body then:(void (^)(id json, NSData *raw, NSString *error))done;
- (void)stop;
@end

@implementation Backend {
    NSTask *_task;
    NSPipe *_input;
    NSString *_token;
    NSURLSession *_web;
}
- (void)startWithData:(NSString *)db ready:(void (^)(NSString *))ready {
    NSString *code = [NSBundle.mainBundle.resourcePath stringByAppendingPathComponent:@"backend"];
    NSURLSessionConfiguration *c = NSURLSessionConfiguration.ephemeralSessionConfiguration;
    c.connectionProxyDictionary = @{};
    c.timeoutIntervalForRequest = 120;
    _web = [NSURLSession sessionWithConfiguration:c delegate:nil delegateQueue:NSOperationQueue.mainQueue];
    _task = [NSTask new];
    _task.executableURL = [NSURL fileURLWithPath:@"/usr/bin/python3"];
    _task.arguments = @[@"-m", @"telemetry", @"--db", db, @"desktop"];
    _task.currentDirectoryURL = [NSURL fileURLWithPath:code];
    NSMutableDictionary *env = NSProcessInfo.processInfo.environment.mutableCopy;
    env[@"PYTHONDONTWRITEBYTECODE"] = @"1";  // the signed app bundle must not change
    _task.environment = env;
    _input = [NSPipe pipe];  // the backend stops when this closes
    NSPipe *output = [NSPipe pipe], *errors = [NSPipe pipe];
    _task.standardInput = _input; _task.standardOutput = output; _task.standardError = errors;
    NSMutableData *errText = [NSMutableData data], *outText = [NSMutableData data];
    errors.fileHandleForReading.readabilityHandler = ^(NSFileHandle *h) {
        NSData *d = h.availableData;
        if (!d.length) { h.readabilityHandler = nil; return; }
        dispatch_async(dispatch_get_main_queue(), ^{ if (errText.length < 20000) [errText appendData:d]; });
    };
    __block BOOL answered = NO;
    __weak Backend *weak = self;
    output.fileHandleForReading.readabilityHandler = ^(NSFileHandle *h) {
        NSData *d = h.availableData;
        if (!d.length) { h.readabilityHandler = nil; return; }
        dispatch_async(dispatch_get_main_queue(), ^{
            Backend *me = weak;
            if (!me || answered) return;
            [outText appendData:d];
            NSDictionary *hello = [NSJSONSerialization JSONObjectWithData:outText options:0 error:nil];
            if (![hello isKindOfClass:NSDictionary.class]) return;
            answered = YES;
            me->_base = [NSURL URLWithString:[NSString stringWithFormat:@"http://127.0.0.1:%@/", hello[@"port"]]];
            me->_token = hello[@"token"];
            ready(nil);
        });
    };
    _task.terminationHandler = ^(NSTask *) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC / 4), dispatch_get_main_queue(), ^{
            Backend *me = weak;
            if (!me) return;
            if (!answered) {
                answered = YES;
                ready([[NSString alloc] initWithData:errText encoding:NSUTF8StringEncoding] ?: @"");
            } else if (me.exited) me.exited();
        });
    };
    NSError *error = nil;
    if (![_task launchAndReturnError:&error]) { answered = YES; ready(error.localizedDescription); }
}
- (void)call:(NSString *)path body:(NSDictionary *)body then:(void (^)(id, NSData *, NSString *))done {
    NSURL *url = [NSURL URLWithString:[@"api/" stringByAppendingString:path] relativeToURL:_base];
    if (!_base || !url) return;
    NSMutableURLRequest *r = [NSMutableURLRequest requestWithURL:url];
    [r setValue:_token forHTTPHeaderField:@"X-Token"];
    if (body) { r.HTTPMethod = @"POST"; r.HTTPBody = [NSJSONSerialization dataWithJSONObject:body options:0 error:nil]; }
    [[_web dataTaskWithRequest:r completionHandler:^(NSData *data, NSURLResponse *response, NSError *error) {
        id json = data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:nil] : nil;
        NSInteger code = [(NSHTTPURLResponse *)response statusCode];
        NSString *problem = error.localizedDescription;
        if (!problem && code != 200) problem = [json isKindOfClass:NSDictionary.class] ? json[@"error"] : @"The request failed.";
        done(json, data, problem);
    }] resume];
}
- (void)stop {
    self.exited = nil;
    [_input.fileHandleForWriting closeAndReturnError:nil];
    NSDate *limit = [NSDate dateWithTimeIntervalSinceNow:12];  // time to turn the load off cleanly
    while (_task.isRunning && limit.timeIntervalSinceNow > 0)
        [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.05]];
    if (_task.isRunning) [_task terminate];
}
@end

#pragma mark - App

@interface App : NSObject <NSApplicationDelegate, NSTableViewDataSource, NSTableViewDelegate, NSToolbarDelegate,
                          NSMenuItemValidation, NSToolbarItemValidation, WKScriptMessageHandler, WKNavigationDelegate>
@end

@implementation App {
    NSWindow *_window, *_sheet;
    NSTableView *_table;
    WKWebView *_page;
    Backend *_backend;
    NSArray<Row *> *_rows;
    Row *_current;
    NSArray *_runs;
    NSString *_dataFolder, *_state;
    NSTimer *_timer;
    id<NSObject> _activity;
    BOOL _testing, _polling, _quitting;
    NSInteger _seen;
    NSPopUpButton *_length, *_load;
    Inspector *_inspector;
    PageHolder *_holder;
    NSView *_transport, *_panel;
    NSButton *_play;
    NSSlider *_scrub;
    NSTextField *_clock;
    NSPopUpButton *_speed;
    NSSegmentedControl *_views;
    NSLayoutConstraint *_transportCenter;
    NSString *_lastInsets, *_mode;
    BOOL _playing, _inspectorWanted;
    NSString *_progress;
    NSTextField *_name;
}

- (void)applicationDidFinishLaunching:(NSNotification *)note {
    [self buildMenus];
    [self buildWindow];
    NSString *folder = [NSBundle.mainBundle objectForInfoDictionaryKey:@"TCDataFolder"];
    if (!folder.length) {
        NSURL *support = [NSFileManager.defaultManager URLsForDirectory:NSApplicationSupportDirectory inDomains:NSUserDomainMask].firstObject;
        folder = [support URLByAppendingPathComponent:@"Thermal Checkup"].path;
    }
    _dataFolder = folder;
    _backend = [Backend new];
    __weak App *weak = self;
    _backend.exited = ^{ [weak alert:@"Thermal Checkup stopped working" text:@"The part that reads the sensors closed. Any load is off. Quit and open the app again." critical:YES]; };
    [_backend startWithData:[folder stringByAppendingPathComponent:@"telemetry.sqlite"] ready:^(NSString *error) {
        App *me = weak;
        if (!me) return;
        if (error) {
            BOOL tools = [error containsString:@"xcode-select"] || [error containsString:@"xcrun"];
            [me alert:@"Thermal Checkup can’t start" text:tools ? @"Apple’s Command Line Tools are missing. Open Terminal, run “xcode-select --install”, then open this app again." : error critical:YES];
            return;
        }
        [me reloadRunsAndSelect:0];
        me->_timer = [NSTimer scheduledTimerWithTimeInterval:1 repeats:YES block:^(NSTimer *) { [weak poll]; }];
    }];
}

#pragma mark Window

- (void)buildWindow {
    _table = [NSTableView new];
    _table.style = NSTableViewStyleSourceList;
    _table.headerView = nil;
    _table.floatsGroupRows = NO;
    _table.rowSizeStyle = NSTableViewRowSizeStyleDefault;
    _table.usesAutomaticRowHeights = NO;
    [_table addTableColumn:[[NSTableColumn alloc] initWithIdentifier:@"main"]];
    _table.dataSource = self; _table.delegate = self;
    _table.accessibilityLabel = @"Sections and tests";
    NSScrollView *scroll = [NSScrollView new];
    scroll.documentView = _table; scroll.drawsBackground = NO; scroll.hasVerticalScroller = YES;
    NSViewController *side = [NSViewController new];
    side.view = scroll;

    WKWebViewConfiguration *config = [WKWebViewConfiguration new];
    config.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
    [config.userContentController addScriptMessageHandler:self name:@"app"];
    _page = [[WKWebView alloc] initWithFrame:NSMakeRect(0, 0, 900, 700) configuration:config];
    _page.navigationDelegate = self;
    NSViewController *main = [NSViewController new];
    // Pages fill the window and run under the glass. They are told how much of them it covers.
    PageHolder *holder = _holder = [PageHolder new];
    _page.translatesAutoresizingMaskIntoConstraints = NO;
    [holder addSubview:_page];
    [NSLayoutConstraint activateConstraints:@[
        [_page.topAnchor constraintEqualToAnchor:holder.topAnchor], [_page.bottomAnchor constraintEqualToAnchor:holder.bottomAnchor],
        [_page.leadingAnchor constraintEqualToAnchor:holder.leadingAnchor], [_page.trailingAnchor constraintEqualToAnchor:holder.trailingAnchor]]];
    // Setting this turns off WebKit's own insets, which would stop the page at the toolbar.
    SetIfAvailable(_page, @"obscuredContentInsets", [NSValue valueWithEdgeInsets:NSEdgeInsetsZero]);
    __weak App *weakSelf = self;
    holder.insetsChanged = ^{ [weakSelf sendInsets]; };
    [self buildTransportIn:holder];
    main.view = holder;
    _inspector = [Inspector new];
    _inspector.send = ^(NSString *name, id value) { [weakSelf act:name value:value]; };
    _inspectorWanted = YES;
    _panel = GlassView(_inspector.view, 20);
    _panel.translatesAutoresizingMaskIntoConstraints = NO;
    _panel.hidden = YES;
    [holder addSubview:_panel];
    [NSLayoutConstraint activateConstraints:@[
        [_panel.topAnchor constraintEqualToAnchor:holder.safeAreaLayoutGuide.topAnchor constant:8],
        [_panel.bottomAnchor constraintEqualToAnchor:holder.bottomAnchor constant:-12],
        [_panel.trailingAnchor constraintEqualToAnchor:holder.safeAreaLayoutGuide.trailingAnchor constant:-12],
        [_panel.widthAnchor constraintEqualToConstant:PanelWidth]]];

    NSSplitViewController *split = [NSSplitViewController new];
    NSSplitViewItem *left = [NSSplitViewItem sidebarWithViewController:side];
    left.minimumThickness = 200; left.maximumThickness = 320; left.canCollapse = YES;
    NSSplitViewItem *right = [NSSplitViewItem splitViewItemWithViewController:main];
    right.minimumThickness = 520;
    SetIfAvailable(right, @"automaticallyAdjustsSafeAreaInsets", @YES);
    [split addSplitViewItem:left]; [split addSplitViewItem:right];
    split.splitView.autosaveName = @"MainSplit3";

    _window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 1180, 780)
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable | NSWindowStyleMaskFullSizeContentView
        backing:NSBackingStoreBuffered defer:NO];
    _window.releasedWhenClosed = NO;
    _window.title = @"Thermal Checkup";
    _window.contentViewController = split;
    _window.contentMinSize = NSMakeSize(760, 520);
    [_window setContentSize:NSMakeSize(1180, 780)];
    _window.toolbarStyle = NSWindowToolbarStyleUnified;
    _window.titlebarAppearsTransparent = YES;  // no strip behind the glass buttons
    _window.titlebarSeparatorStyle = NSTitlebarSeparatorStyleNone;
    NSToolbar *bar = [[NSToolbar alloc] initWithIdentifier:@"MainToolbar3"];
    bar.delegate = self; bar.allowsUserCustomization = YES; bar.autosavesConfiguration = YES;
    bar.displayMode = NSToolbarDisplayModeIconOnly;
    _window.toolbar = bar;
    [_window center];
    [_window setFrameAutosaveName:@"MainWindow"];
    [_window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
    [self rebuildRows];
}

- (NSArray *)toolbarDefaultItemIdentifiers:(NSToolbar *)bar {
    return @[NSToolbarToggleSidebarItemIdentifier, NSToolbarSidebarTrackingSeparatorItemIdentifier, NSToolbarFlexibleSpaceItemIdentifier, @"views", NSToolbarFlexibleSpaceItemIdentifier, @"export", NSToolbarSpaceItemIdentifier, @"stop", @"new", NSToolbarSpaceItemIdentifier, @"inspector"];
}
- (NSArray *)toolbarAllowedItemIdentifiers:(NSToolbar *)bar {
    return [NSOrderedSet orderedSetWithArray:[self toolbarDefaultItemIdentifiers:bar]].array;
}
- (NSToolbarItem *)toolbar:(NSToolbar *)bar itemForItemIdentifier:(NSString *)ident willBeInsertedIntoToolbar:(BOOL)flag {
    NSDictionary *all = @{@"new": @[@"New Test", @"plus", @"newTest:", @"Start a new test"],
                          @"stop": @[@"Stop Test", @"stop.fill", @"stopTest:", @"Stop the test and turn the load off"],
                          @"inspector": @[@"Inspector", @"sidebar.right", @"toggleControls:", @"Show or hide the 3D controls"],
                          @"export": @[@"Export Report", @"square.and.arrow.up", @"exportReport:", @"Save this report as a file"]};
    if ([ident isEqual:@"views"]) {
        NSSegmentedControl *views = [NSSegmentedControl segmentedControlWithLabels:@[@"Whole", @"Exploded", @"Cutaway", @"Underside", @"Battery"]
            trackingMode:NSSegmentSwitchTrackingSelectOne target:self action:@selector(viewChanged:)];
        views.accessibilityLabel = @"3D view";
        if (flag) _views = views;  // the customization sheet asks for its own copies
        NSToolbarItem *item = [[NSToolbarItem alloc] initWithItemIdentifier:ident];
        item.label = item.paletteLabel = @"3D View"; item.view = views;
        return item;
    }
    NSArray *d = all[ident];
    if (!d) return nil;
    NSToolbarItem *item = [[NSToolbarItem alloc] initWithItemIdentifier:ident];
    item.label = item.paletteLabel = d[0];
    item.image = [NSImage imageWithSystemSymbolName:d[1] accessibilityDescription:d[0]];
    item.target = self; item.action = NSSelectorFromString(d[2]); item.toolTip = d[3];
    item.bordered = YES;
    if ([ident isEqual:@"new"]) SetIfAvailable(item, @"style", @1);  // prominent: the main action
    return item;
}
- (BOOL)allows:(SEL)action {
    if (action == @selector(newTest:)) return _backend.base && !_testing && !_sheet;
    if (action == @selector(stopTest:)) return _testing;
    if (action == @selector(exportReport:)) return _current.kind == KindRun;
    if (action == @selector(toggleControls:) || action == @selector(menuView:)) return _current.kind == KindTwin;
    if (action == @selector(goNow:) || action == @selector(goTwin:) || action == @selector(goCompare:) || action == @selector(goBattery:)) return _backend.base != nil;
    return YES;
}
- (BOOL)validateMenuItem:(NSMenuItem *)item {
    if (item.action == @selector(menuView:)) item.state = _views.selectedSegment == item.tag ? NSControlStateValueOn : NSControlStateValueOff;
    if (item.action == @selector(toggleControls:)) item.title = _panel.hidden ? @"Show Inspector" : @"Hide Inspector";
    return [self allows:item.action];
}
- (BOOL)validateToolbarItem:(NSToolbarItem *)item { return [self allows:item.action]; }

#pragma mark Menus

- (void)buildMenus {
    NSMenu *bar = [NSMenu new];
    NSMenu *(^menu)(NSString *) = ^(NSString *title) {
        NSMenuItem *top = [bar addItemWithTitle:title action:nil keyEquivalent:@""];
        top.submenu = [[NSMenu alloc] initWithTitle:title];
        return top.submenu;
    };
    NSMenuItem *(^add)(NSMenu *, NSString *, SEL, NSString *) = ^(NSMenu *m, NSString *t, SEL a, NSString *k) { return [m addItemWithTitle:t action:a keyEquivalent:k]; };
    NSMenu *app = menu(@"Thermal Checkup");
    add(app, @"About Thermal Checkup", @selector(orderFrontStandardAboutPanel:), @"");
    [app addItem:NSMenuItem.separatorItem];
    add(app, @"Hide Thermal Checkup", @selector(hide:), @"h");
    add(app, @"Hide Others", @selector(hideOtherApplications:), @"h").keyEquivalentModifierMask = NSEventModifierFlagCommand | NSEventModifierFlagOption;
    add(app, @"Show All", @selector(unhideAllApplications:), @"");
    [app addItem:NSMenuItem.separatorItem];
    add(app, @"Quit Thermal Checkup", @selector(terminate:), @"q");
    NSMenu *file = menu(@"File");
    add(file, @"New Test…", @selector(newTest:), @"n").target = self;
    add(file, @"Stop Test", @selector(stopTest:), @".").target = self;
    [file addItem:NSMenuItem.separatorItem];
    add(file, @"Export Report…", @selector(exportReport:), @"E").target = self;
    add(file, @"Show Data in Finder", @selector(showData:), @"").target = self;
    [file addItem:NSMenuItem.separatorItem];
    add(file, @"Close Window", @selector(performClose:), @"w");
    NSMenu *edit = menu(@"Edit");
    add(edit, @"Undo", @selector(undo:), @"z"); add(edit, @"Redo", @selector(redo:), @"Z");
    [edit addItem:NSMenuItem.separatorItem];
    add(edit, @"Cut", @selector(cut:), @"x"); add(edit, @"Copy", @selector(copy:), @"c");
    add(edit, @"Paste", @selector(paste:), @"v"); add(edit, @"Select All", @selector(selectAll:), @"a");
    NSMenu *view = menu(@"View");
    add(view, @"Now", @selector(goNow:), @"1").target = self;
    add(view, @"3D Model", @selector(goTwin:), @"2").target = self;
    add(view, @"Compare", @selector(goCompare:), @"3").target = self;
    add(view, @"Battery", @selector(goBattery:), @"4").target = self;
    [view addItem:NSMenuItem.separatorItem];
    NSMenu *angles = [[NSMenu alloc] initWithTitle:@"3D View"];
    [view addItemWithTitle:@"3D View" action:nil keyEquivalent:@""].submenu = angles;
    [@[@"Whole Mac", @"Exploded", @"Cutaway", @"Underside", @"Battery"] enumerateObjectsUsingBlock:^(NSString *t, NSUInteger i, BOOL *) {
        NSMenuItem *m = add(angles, t, @selector(menuView:), [NSString stringWithFormat:@"%lu", i + 1]);
        m.keyEquivalentModifierMask = NSEventModifierFlagCommand | NSEventModifierFlagOption; m.tag = i; m.target = self;
    }];
    NSMenuItem *controls = add(view, @"Show Inspector", @selector(toggleControls:), @"i");
    controls.keyEquivalentModifierMask = NSEventModifierFlagCommand | NSEventModifierFlagOption; controls.target = self;
    add(view, @"Show Sidebar", @selector(toggleSidebar:), @"s").keyEquivalentModifierMask = NSEventModifierFlagCommand | NSEventModifierFlagControl;
    add(view, @"Customize Toolbar…", @selector(runToolbarCustomizationPalette:), @"");
    [view addItem:NSMenuItem.separatorItem];
    add(view, @"Enter Full Screen", @selector(toggleFullScreen:), @"f").keyEquivalentModifierMask = NSEventModifierFlagCommand | NSEventModifierFlagControl;
    NSMenu *win = menu(@"Window");
    add(win, @"Minimize", @selector(performMiniaturize:), @"m"); add(win, @"Zoom", @selector(performZoom:), @"");
    [win addItem:NSMenuItem.separatorItem];
    add(win, @"Bring All to Front", @selector(arrangeInFront:), @"");
    NSMenu *help = menu(@"Help");
    add(help, @"Show Log", @selector(showLog:), @"").target = self;
    NSApp.mainMenu = bar; NSApp.windowsMenu = win; NSApp.helpMenu = help;
}
- (void)goNow:(id)s { [self selectKind:KindNow run:0]; }
- (void)goTwin:(id)s { [self selectKind:KindTwin run:0]; }
- (void)goCompare:(id)s { [self selectKind:KindCompare run:0]; }
- (void)goBattery:(id)s { [self selectKind:KindBattery run:0]; }
- (void)showData:(id)s { [NSWorkspace.sharedWorkspace openURL:[NSURL fileURLWithPath:_dataFolder]]; }
- (void)showLog:(id)s { [NSWorkspace.sharedWorkspace openURL:[NSURL fileURLWithPath:[_dataFolder stringByAppendingPathComponent:@"app.log"]]]; }

#pragma mark Sidebar

- (void)rebuildRows {
    NSMutableArray *r = [NSMutableArray array];
    [r addObject:[Row kind:KindHeader title:@"This Mac" detail:nil symbol:nil]];
    [r addObject:[Row kind:KindNow title:@"Now" detail:nil symbol:@"thermometer"]];
    [r addObject:[Row kind:KindTwin title:@"3D Model" detail:nil symbol:@"cube.transparent"]];
    [r addObject:[Row kind:KindCompare title:@"Compare" detail:nil symbol:@"arrow.left.arrow.right"]];
    [r addObject:[Row kind:KindBattery title:@"Battery" detail:nil symbol:@"battery.100"]];
    if (_testing || _runs.count) [r addObject:[Row kind:KindHeader title:@"Tests" detail:nil symbol:nil]];
    if (_testing) [r addObject:[Row kind:KindLive title:@"Current Test" detail:_progress ?: @"Starting" symbol:@"waveform.path.ecg"]];
    NSISO8601DateFormatter *iso = [NSISO8601DateFormatter new], *isoMs = [NSISO8601DateFormatter new];
    isoMs.formatOptions |= NSISO8601DateFormatWithFractionalSeconds;
    NSDateFormatter *nice = [NSDateFormatter new];
    nice.dateStyle = NSDateFormatterMediumStyle; nice.timeStyle = NSDateFormatterShortStyle; nice.doesRelativeDateFormatting = YES;
    for (NSDictionary *run in _runs) {
        NSString *status = run[@"status"];
        if (_testing && [status isEqual:@"running"]) continue;
        NSDate *when = [isoMs dateFromString:run[@"started_utc"]] ?: [iso dateFromString:run[@"started_utc"]];
        BOOL ok = [status isEqual:@"complete"];
        NSString *detail = when ? [nice stringFromDate:when] : @"";
        if (!ok) detail = [NSString stringWithFormat:@"%@, %@", [status isEqual:@"aborted"] ? @"Stopped early" : @"Not finished", detail];
        Row *row = [Row kind:KindRun title:run[@"label"] detail:detail symbol:ok ? @"doc.text" : @"exclamationmark.triangle"];
        row.runID = [run[@"id"] integerValue];
        [r addObject:row];
    }
    _rows = r;
    Row *old = _current;
    [_table reloadData];
    if (old) [self highlight:old.kind run:old.runID];
}
- (NSInteger)highlight:(Kind)kind run:(NSInteger)run {
    for (NSUInteger i = 0; i < _rows.count; i++)
        if (_rows[i].kind == kind && _rows[i].runID == run) {
            if (_table.selectedRow != (NSInteger)i) [_table selectRowIndexes:[NSIndexSet indexSetWithIndex:i] byExtendingSelection:NO];
            [_table scrollRowToVisible:i];
            return i;
        }
    return -1;
}
- (void)selectKind:(Kind)kind run:(NSInteger)run {
    if ([self highlight:kind run:run] < 0 && kind != KindNow) [self selectKind:KindNow run:0];
}
- (NSInteger)numberOfRowsInTableView:(NSTableView *)t { return _rows.count; }
- (BOOL)tableView:(NSTableView *)t isGroupRow:(NSInteger)i { return _rows[i].kind == KindHeader; }
- (BOOL)tableView:(NSTableView *)t shouldSelectRow:(NSInteger)i { return _rows[i].kind != KindHeader; }
- (CGFloat)tableView:(NSTableView *)t heightOfRow:(NSInteger)i { return _rows[i].detail ? 44 : 28; }
- (NSView *)tableView:(NSTableView *)t viewForTableColumn:(NSTableColumn *)c row:(NSInteger)i {
    Row *row = _rows[i];
    NSTableCellView *cell = [NSTableCellView new];
    NSTextField *title = [NSTextField labelWithString:row.title];
    title.lineBreakMode = NSLineBreakByTruncatingTail;
    [title setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow forOrientation:NSLayoutConstraintOrientationHorizontal];
    NSStackView *text = [NSStackView stackViewWithViews:@[title]];
    text.orientation = NSUserInterfaceLayoutOrientationVertical; text.alignment = NSLayoutAttributeLeading; text.spacing = 1;
    if (row.detail) {
        NSTextField *d = [NSTextField labelWithString:row.detail];
        d.font = [NSFont preferredFontForTextStyle:NSFontTextStyleSubheadline options:@{}];
        d.textColor = NSColor.secondaryLabelColor; d.lineBreakMode = NSLineBreakByTruncatingTail;
        [d setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow forOrientation:NSLayoutConstraintOrientationHorizontal];
        [text addArrangedSubview:d];
    }
    NSMutableArray *parts = [NSMutableArray array];
    if (row.symbol) {
        NSImageView *icon = [NSImageView imageViewWithImage:[NSImage imageWithSystemSymbolName:row.symbol accessibilityDescription:nil] ?: [NSImage new]];
        [icon.widthAnchor constraintEqualToConstant:20].active = YES;
        cell.imageView = icon;
        [parts addObject:icon];
    } else {
        title.font = [NSFont systemFontOfSize:NSFont.smallSystemFontSize weight:NSFontWeightSemibold];
        title.textColor = NSColor.secondaryLabelColor;
    }
    [parts addObject:text];
    NSStackView *line = [NSStackView stackViewWithViews:parts];
    line.spacing = 6; line.translatesAutoresizingMaskIntoConstraints = NO;
    cell.textField = title;
    [cell addSubview:line];
    [NSLayoutConstraint activateConstraints:@[
        [line.leadingAnchor constraintEqualToAnchor:cell.leadingAnchor constant:2],
        [line.trailingAnchor constraintLessThanOrEqualToAnchor:cell.trailingAnchor constant:-4],
        [line.centerYAnchor constraintEqualToAnchor:cell.centerYAnchor]]];
    return cell;
}
- (void)tableViewSelectionDidChange:(NSNotification *)n {
    NSInteger i = _table.selectedRow;
    if (i < 0) return;
    Row *row = _rows[i];
    if (_current && _current.kind == row.kind && _current.runID == row.runID) { _current = row; return; }
    _current = row;
    [self showCurrent];
}
- (void)showCurrent {
    if (!_backend.base) return;
    NSString *path = @"?embedded#now";
    switch (_current.kind) {
        case KindTwin: path = _current.runID ? [NSString stringWithFormat:@"twin?embedded&run=%ld", (long)_current.runID] : @"twin?embedded"; break;
        case KindCompare: path = @"?embedded#compare"; break;
        case KindBattery: path = @"?embedded#battery"; break;
        case KindLive: path = @"?embedded#live"; break;
        case KindRun: path = [NSString stringWithFormat:@"?embedded#run/%ld", (long)_current.runID]; break;
        default: break;
    }
    [self load:path title:_current.title];
}
- (void)load:(NSString *)path title:(NSString *)title {
    _window.title = title;
    BOOL three = _current.kind == KindTwin;
    _panel.hidden = YES;  // both appear when the 3D page reports in
    _transport.hidden = YES;
    _views.enabled = three;
    [self tidyToolbar];
    if (!_testing) _window.subtitle = _current.kind == KindRun ? _current.detail ?: @"" : @"";
    NSURL *url = [NSURL URLWithString:path relativeToURL:_backend.base].absoluteURL;
    BOOL samePage = _page.URL && [_page.URL.path isEqual:url.path] && [_page.URL.query isEqual:url.query];
    if (samePage && url.fragment) {  // the page switches by itself
        [_page evaluateJavaScript:[NSString stringWithFormat:@"location.hash=%@", [self js:[@"#" stringByAppendingString:url.fragment]]] completionHandler:nil];
    } else [_page loadRequest:[NSURLRequest requestWithURL:url]];
    [_window.toolbar validateVisibleItems];
}
// Show only the commands that make sense right now. All of them stay in the menus.
- (void)tidyToolbar {
    BOOL three = _current.kind == KindTwin;
    NSDictionary *show = @{@"views": @(three), @"inspector": @(three), @"export": @(_current.kind == KindRun), @"stop": @(_testing), @"new": @(!_testing)};
    for (NSToolbarItem *i in _window.toolbar.items)
        if (show[i.itemIdentifier]) SetIfAvailable(i, @"hidden", @(![show[i.itemIdentifier] boolValue]));
}
- (NSString *)js:(NSString *)text {
    NSData *d = [NSJSONSerialization dataWithJSONObject:@[text] options:0 error:nil];
    NSString *s = [[NSString alloc] initWithData:d encoding:NSUTF8StringEncoding];
    return [s substringWithRange:NSMakeRange(1, s.length - 2)];
}

#pragma mark Web content

- (void)userContentController:(WKUserContentController *)c didReceiveScriptMessage:(WKScriptMessage *)m {
    NSDictionary *d = m.body;
    if (![d isKindOfClass:NSDictionary.class]) return;
    if (d[@"ready"]) { _lastInsets = nil; [self sendInsets]; return; }
    if ([d[@"twin"] isKindOfClass:NSDictionary.class]) { [self showTwinState:d[@"twin"]]; return; }
    if (d[@"failed"]) { [self alert:@"The 3D model couldn’t open" text:[d[@"failed"] description] critical:NO]; return; }
    if (![d[@"open"] isEqual:@"twin"]) return;
    NSInteger run = [d[@"run"] respondsToSelector:@selector(integerValue)] ? [d[@"run"] integerValue] : 0;
    [self selectKind:KindTwin run:0];
    if (run) [self load:[NSString stringWithFormat:@"twin?embedded&run=%ld", (long)run] title:@"3D Model"];
    else if ([d[@"view"] isEqual:@"battery"]) [self load:@"twin?embedded&view=battery" title:@"3D Model"];
}
- (void)webView:(WKWebView *)w decidePolicyForNavigationAction:(WKNavigationAction *)a decisionHandler:(void (^)(WKNavigationActionPolicy))decide {
    NSURL *u = a.request.URL;
    BOOL mine = [u.host isEqual:_backend.base.host] && [u.port isEqual:_backend.base.port];
    decide(mine || [u.scheme isEqual:@"about"] ? WKNavigationActionPolicyAllow : WKNavigationActionPolicyCancel);
}
- (void)webViewWebContentProcessDidTerminate:(WKWebView *)w { [w reload]; }

#pragma mark 3D controls

- (void)act:(NSString *)name value:(id)value {
    NSData *d = [NSJSONSerialization dataWithJSONObject:@[value ?: NSNull.null] options:0 error:nil];
    NSString *v = [[NSString alloc] initWithData:d encoding:NSUTF8StringEncoding];
    [_page evaluateJavaScript:[NSString stringWithFormat:@"window.__twin && __twin.act(%@, %@[0]); 0", [self js:name], v] completionHandler:nil];
}
- (void)sendInsets {
    NSEdgeInsets i = _holder.safeAreaInsets;
    CGFloat right = i.right + (_panel.hidden ? 0 : PanelWidth + 12);
    NSString *key = [NSString stringWithFormat:@"%.0f %.0f %.0f", i.left, i.top, right];
    if ([key isEqual:_lastInsets]) return;
    _lastInsets = key;
    [_page evaluateJavaScript:[NSString stringWithFormat:@"window.__insets && __insets({l:%f, r:%f, t:%f}); 0", i.left, right, i.top] completionHandler:nil];
    if (_backend.base) [_backend call:@"note" body:@{@"text": [NSString stringWithFormat:@"layout: page %@, glass covers left/top/right %@, glass class %d", NSStringFromSize(_page.frame.size), key, NSClassFromString(@"NSGlassEffectView") != nil]} then:^(id, NSData *, NSString *) {}];
}
- (void)buildTransportIn:(NSView *)holder {
    _play = [NSButton buttonWithImage:[NSImage imageWithSystemSymbolName:@"play.fill" accessibilityDescription:@"Play"] target:self action:@selector(playPressed:)];
    _play.bordered = NO;
    _scrub = [NSSlider sliderWithValue:0 minValue:0 maxValue:1 target:self action:@selector(scrubbed:)];
    _scrub.accessibilityLabel = @"Time in the recording";
    [_scrub.widthAnchor constraintEqualToConstant:260].active = YES;
    _clock = [NSTextField labelWithString:@"0:00"];
    _clock.font = [NSFont monospacedDigitSystemFontOfSize:NSFont.systemFontSize weight:NSFontWeightRegular];
    _speed = [NSPopUpButton new];
    [_speed addItemsWithTitles:@[@"1×", @"20×", @"100×"]];
    _speed.bordered = NO; _speed.target = self; _speed.action = @selector(speedChanged:); _speed.accessibilityLabel = @"Speed";
    NSStackView *bar = [NSStackView stackViewWithViews:@[_play, _scrub, _clock, _speed]];
    bar.spacing = 12; bar.edgeInsets = NSEdgeInsetsMake(0, 18, 0, 14);
    [bar.heightAnchor constraintEqualToConstant:44].active = YES;
    _transport = GlassView(bar, 22);
    _transport.translatesAutoresizingMaskIntoConstraints = NO;
    _transport.hidden = YES;
    [holder addSubview:_transport];
    _transportCenter = [_transport.centerXAnchor constraintEqualToAnchor:holder.safeAreaLayoutGuide.centerXAnchor];
    [NSLayoutConstraint activateConstraints:@[
        [_transport.bottomAnchor constraintEqualToAnchor:holder.bottomAnchor constant:-176],  // above the chart card
        [_transport.heightAnchor constraintEqualToConstant:44]]];
    _transportCenter.active = YES;
}
- (void)showTwinState:(NSDictionary *)s {
    if (_current.kind != KindTwin) return;
    _panel.hidden = !_inspectorWanted;
    _transportCenter.constant = _panel.hidden ? 0 : -(PanelWidth + 12) / 2;
    [self sendInsets];
    [_inspector update:s];
    _mode = s[@"mode"];
    BOOL replay = [_mode isEqual:@"replay"], sandbox = [_mode isEqual:@"sandbox"];
    _playing = [s[@"playing"] boolValue];
    _transport.hidden = !(replay || sandbox);
    _scrub.hidden = !replay;
    NSString *symbol = sandbox ? @"arrow.counterclockwise" : _playing ? @"pause.fill" : @"play.fill";
    NSString *name = sandbox ? @"Start Again" : _playing ? @"Pause" : @"Play";
    if (![_play.toolTip isEqual:name]) { _play.image = [NSImage imageWithSystemSymbolName:symbol accessibilityDescription:name]; _play.toolTip = name; }
    if (replay) { _scrub.maxValue = [s[@"end"] doubleValue]; if (!(NSEvent.pressedMouseButtons & 1)) _scrub.doubleValue = [s[@"t"] doubleValue]; }
    NSInteger t = [s[@"t"] integerValue];
    _clock.stringValue = [NSString stringWithFormat:@"%ld:%02ld", (long)(t / 60), (long)(t % 60)];
    NSInteger speed = [s[@"speed"] integerValue];
    [_speed selectItemAtIndex:speed >= 100 ? 2 : speed >= 20 ? 1 : 0];
    NSUInteger v = [@[@"whole", @"exploded", @"cutaway", @"underside", @"battery"] indexOfObject:s[@"view"] ?: @""];
    if (v != NSNotFound) _views.selectedSegment = v;
}
- (void)playPressed:(id)s { if ([_mode isEqual:@"sandbox"]) [self act:@"restart" value:nil]; else [self act:@"play" value:@(!_playing)]; }
- (void)scrubbed:(id)s { [self act:@"seek" value:@(_scrub.doubleValue)]; }
- (void)speedChanged:(id)s { [self act:@"speed" value:@[@1, @20, @100][_speed.indexOfSelectedItem]]; }
- (void)showAngle:(NSInteger)i { if (i >= 0 && i < 5) [self act:@"view" value:@[@"whole", @"exploded", @"cutaway", @"underside", @"battery"][i]]; }
- (void)viewChanged:(id)s { [self showAngle:_views.selectedSegment]; }
- (void)menuView:(NSMenuItem *)m { _views.selectedSegment = m.tag; [self showAngle:m.tag]; }
- (void)toggleControls:(id)s {
    _inspectorWanted = _panel.hidden;
    _panel.hidden = !_inspectorWanted;
    [self sendInsets];
}

#pragma mark Tests

- (void)newTest:(id)sender {
    if (![self allows:@selector(newTest:)]) return;
    _length = [NSPopUpButton new];
    [_length addItemsWithTitles:@[@"Quick, 8 minutes", @"Baseline, 55 minutes", @"Steady, 2 hours"]];
    _load = [NSPopUpButton new];
    [_load addItemsWithTitles:@[@"CPU", @"GPU", @"CPU and GPU"]];
    _name = [NSTextField new];
    _name.placeholderString = @"Optional";
    NSTextField *(^label)(NSString *) = ^(NSString *s) { return [NSTextField labelWithString:s]; };
    NSGridView *grid = [NSGridView gridViewWithViews:@[@[label(@"Length:"), _length], @[label(@"Load:"), _load], @[label(@"Name:"), _name]]];
    grid.rowSpacing = 10; grid.columnSpacing = 8; grid.rowAlignment = NSGridRowAlignmentFirstBaseline;
    [grid columnAtIndex:0].xPlacement = NSGridCellPlacementTrailing;
    [_name.widthAnchor constraintEqualToConstant:250].active = YES;
    NSTextField *title = label(@"New Test");
    title.font = [NSFont preferredFontForTextStyle:NSFontTextStyleHeadline options:@{}];
    NSTextField *info = [NSTextField wrappingLabelWithString:@"Put the Mac on a hard table, plugged in, and close other apps. The case can get uncomfortably hot, so keep your hands off it.\n\nmacOS will ask for your password to read the power sensors."];
    info.textColor = NSColor.secondaryLabelColor;
    [info.widthAnchor constraintEqualToConstant:340].active = YES;
    NSButton *start = [NSButton buttonWithTitle:@"Start" target:self action:@selector(sheetStart:)];
    start.keyEquivalent = @"\r";
    NSButton *cancel = [NSButton buttonWithTitle:@"Cancel" target:self action:@selector(sheetCancel:)];
    cancel.keyEquivalent = @"\033";
    NSStackView *buttons = [NSStackView stackViewWithViews:@[cancel, start]];
    NSStackView *all = [NSStackView stackViewWithViews:@[title, grid, info, buttons]];
    all.orientation = NSUserInterfaceLayoutOrientationVertical; all.alignment = NSLayoutAttributeLeading; all.spacing = 16;
    all.edgeInsets = NSEdgeInsetsMake(20, 20, 20, 20);
    [buttons.trailingAnchor constraintEqualToAnchor:all.trailingAnchor constant:-20].active = YES;
    _sheet = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 380, 300) styleMask:NSWindowStyleMaskTitled backing:NSBackingStoreBuffered defer:NO];
    _sheet.releasedWhenClosed = NO;
    _sheet.contentView = all;
    [_sheet setContentSize:all.fittingSize];
    _sheet.initialFirstResponder = _name;
    __weak App *weak = self;
    [_window beginSheet:_sheet completionHandler:^(NSModalResponse r) {
        App *me = weak;
        if (!me) return;
        me->_sheet = nil;
        if (r == NSModalResponseOK) [me startTest];
    }];
}
- (void)sheetStart:(id)s { [_window endSheet:_sheet returnCode:NSModalResponseOK]; }
- (void)sheetCancel:(id)s { [_window endSheet:_sheet returnCode:NSModalResponseCancel]; }
- (void)startTest {
    NSDictionary *body = @{@"profile": @[@"quick", @"baseline", @"steady"][_length.indexOfSelectedItem],
                           @"load": @[@"cpu", @"gpu", @"both"][_load.indexOfSelectedItem], @"label": _name.stringValue ?: @""};
    [_backend call:@"start" body:body then:^(id, NSData *, NSString *error) {
        if (error) { [self alert:@"The test didn’t start" text:error critical:NO]; return; }
        self->_seen = 0;
        self->_progress = nil;
        [self setTesting:YES];
        self->_window.subtitle = @"Waiting for your password";
        [self rebuildRows];
        [self selectKind:KindLive run:0];
    }];
}
- (void)setTesting:(BOOL)on {
    if (_testing == on) return;
    _testing = on;
    if (on) _activity = [NSProcessInfo.processInfo beginActivityWithOptions:NSActivityUserInitiated | NSActivityIdleDisplaySleepDisabled reason:@"Thermal test"];
    else if (_activity) { [NSProcessInfo.processInfo endActivity:_activity]; _activity = nil; }
    [self tidyToolbar];
    [_window.toolbar validateVisibleItems];
}
- (void)stopTest:(id)sender {
    if (!_testing) return;
    _window.subtitle = @"Stopping";
    [_backend call:@"stop" body:@{} then:^(id, NSData *, NSString *) {}];
}
- (void)poll {
    if (!_testing || _polling) return;
    _polling = YES;
    NSInteger since = MAX(0, _seen - 1);  // only the newest sample is needed
    [_backend call:[NSString stringWithFormat:@"status/%ld", (long)since] body:nil then:^(NSDictionary *s, NSData *, NSString *error) {
        self->_polling = NO;
        if (error || !self->_testing) return;
        NSString *state = s[@"state"];
        self->_seen = [s[@"n"] integerValue];
        if ([state isEqual:@"running"]) {
            NSDictionary *last = [s[@"samples"] lastObject];
            NSString *phase = @{@"idle": @"Measuring at rest", @"heat": @"Load is on", @"cool": @"Cooling down"}[last[@"phase"]] ?: @"Running";
            if (last && ![self->_window.subtitle isEqual:@"Stopping"]) {
                NSString *left = TimeText([s[@"total_s"] doubleValue] - [last[@"t_s"] doubleValue]);
                self->_window.subtitle = [NSString stringWithFormat:@"%@, %@ left", phase, left];
                [self showProgress:phase];
            }
        } else if ([state isEqual:@"done"] || [state isEqual:@"error"]) {
            [self setTesting:NO];
            self->_window.subtitle = @"";
            if (!NSApp.active) [NSApp requestUserAttention:NSInformationalRequest];
            NSInteger run = [state isEqual:@"done"] ? [s[@"run_id"] integerValue] : 0;
            [self reloadRunsAndSelect:run];
            if ([state isEqual:@"error"] && ![s[@"cancelled"] boolValue])
                [self alert:@"The test stopped" text:[NSString stringWithFormat:@"%@\n\nThe load is off.", s[@"error"]] critical:NO];
        }
    }];
}
- (void)showProgress:(NSString *)text {
    if ([text isEqual:_progress]) return;
    _progress = text;
    for (NSUInteger i = 0; i < _rows.count; i++)
        if (_rows[i].kind == KindLive) {
            _rows[i].detail = text;
            [_table reloadDataForRowIndexes:[NSIndexSet indexSetWithIndex:i] columnIndexes:[NSIndexSet indexSetWithIndex:0]];
        }
}
- (void)reloadRunsAndSelect:(NSInteger)run {
    [_backend call:@"runs" body:nil then:^(NSArray *runs, NSData *, NSString *error) {
        if (!error && [runs isKindOfClass:NSArray.class]) self->_runs = runs;
        BOOL wasLive = self->_current.kind == KindLive;
        [self rebuildRows];
        if (run) [self selectKind:KindRun run:run];
        else if (!self->_current || wasLive) [self selectKind:KindNow run:0];
    }];
}
- (void)exportReport:(id)sender {
    if (_current.kind != KindRun) return;
    NSSavePanel *panel = [NSSavePanel savePanel];
    panel.nameFieldStringValue = [NSString stringWithFormat:@"Thermal Report %ld.html", (long)_current.runID];
    panel.allowedContentTypes = @[UTTypeHTML];
    NSInteger run = _current.runID;
    [panel beginSheetModalForWindow:_window completionHandler:^(NSModalResponse r) {
        if (r != NSModalResponseOK) return;
        [self->_backend call:[NSString stringWithFormat:@"file/%ld", (long)run] body:nil then:^(id, NSData *raw, NSString *error) {
            NSError *e = nil;
            if (error || ![raw writeToURL:panel.URL options:NSDataWritingAtomic error:&e])
                [self alert:@"The report couldn’t be saved" text:error ?: e.localizedDescription critical:NO];
        }];
    }];
}

#pragma mark Alerts and quitting

- (void)alert:(NSString *)title text:(NSString *)text critical:(BOOL)critical {
    NSAlert *a = [NSAlert new];
    a.messageText = title; a.informativeText = text.length > 700 ? [text substringToIndex:700] : text ?: @"";
    a.alertStyle = critical ? NSAlertStyleCritical : NSAlertStyleWarning;
    if (_window.attachedSheet) [a runModal]; else [a beginSheetModalForWindow:_window completionHandler:nil];
}
- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)a { return YES; }
- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)app {
    if (!_testing || _quitting) return NSTerminateNow;
    NSAlert *a = [NSAlert new];
    a.messageText = @"Stop the test and quit?";
    a.informativeText = @"The load will turn off. The data recorded so far is kept.";
    [a addButtonWithTitle:@"Stop and Quit"];
    [a addButtonWithTitle:@"Keep Testing"];
    if ([a runModal] == NSAlertFirstButtonReturn) { _quitting = YES; return NSTerminateNow; }
    [_window makeKeyAndOrderFront:nil];
    return NSTerminateCancel;
}
- (void)applicationWillTerminate:(NSNotification *)n { [_timer invalidate]; [_backend stop]; }
- (BOOL)applicationSupportsSecureRestorableState:(NSApplication *)a { return YES; }
@end

int main() {
    @autoreleasepool {
        NSApplication *app = NSApplication.sharedApplication;
        static App *delegate;
        delegate = [App new];
        app.delegate = delegate;
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        [app run];
    }
}
