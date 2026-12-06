// Compiled together with the native reader by run_mac_pdf_reading_regression.py.
import ScreenCaptureKit
private func check(_ pass: @autoclosure () -> Bool, _ message: String) {
    guard pass() else { fatalError(message) }
}

private func pump(_ seconds: TimeInterval = 0.08) {
    RunLoop.main.run(until: Date(timeIntervalSinceNow: seconds))
}

private extension ClickPDFView {
    func checkWordsBesideRatio() {
        let file = Bundle.main.url(forResource: "click-pdf-ratio", withExtension: "pdf")!
        document = PDFDocument(url: file)!
        enableDataDetectors = false
        let page = document!.page(at: 0)!
        // This font's declared bounds cover several lines. Test at the visible glyphs.
        check(lookupWord(at: CGPoint(x: 101, y: 199), on: page) == "luminous", "word above 1:13")
        check(lookupWord(at: CGPoint(x: 101, y: 159), on: page) == "verdant", "word below 1:13")
        check(lookupWord(at: CGPoint(x: 101, y: 179), on: page) == nil, "ratio must not open a word card")
        check(lookupWord(at: CGPoint(x: 217, y: 82), on: page) == "ephemeral", "word beside 1:13")
    }
}

private func createPDF(at file: URL) {
    var page = CGRect(x: 0, y: 0, width: 600, height: 800)
    let context = CGContext(file as CFURL, mediaBox: &page, nil)!
    let style: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 18), .foregroundColor: NSColor.black]
    let bitmap = CGContext(data: nil, width: 32, height: 16, bitsPerComponent: 8, bytesPerRow: 0,
                           space: CGColorSpace(name: CGColorSpace.sRGB)!,
                           bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
    bitmap.setFillColor(CGColor(srgbRed: 0.12, green: 0.42, blue: 0.84, alpha: 1))
    bitmap.fill(CGRect(x: 0, y: 0, width: 16, height: 16))
    bitmap.setFillColor(CGColor(srgbRed: 0.91, green: 0.48, blue: 0.12, alpha: 1))
    bitmap.fill(CGRect(x: 16, y: 0, width: 16, height: 16))
    let image = bitmap.makeImage()!
    for i in 1...5 {
        context.beginPDFPage(nil)
        context.setFillColor(CGColor(srgbRed: 0.12, green: 0.62, blue: 0.22, alpha: 1))
        context.fill(CGRect(x: 60, y: 450, width: 100, height: 40))
        context.draw(image, in: CGRect(x: 200, y: 450, width: 120, height: 55))
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(cgContext: context, flipped: false)
        ("Read 2:14 and the nearby words." as NSString).draw(at: NSPoint(x: 42, y: 380), withAttributes: style)
        for y in [24, 210, 560, 750] {
            ("The reader on page \(i) at \(y)." as NSString).draw(at: NSPoint(x: 42, y: y), withAttributes: style)
        }
        NSGraphicsContext.restoreGraphicsState()
        context.endPDFPage()
    }
    context.closePDF()
}

@available(macOS 14.4, *)
private func windowImage(_ window: NSWindow) -> NSBitmapImageRep {
    // ScreenCaptureKit composites PDFKit's tiled layers. cacheDisplay can return blank paper.
    let windowID = CGWindowID(window.windowNumber)
    let size = window.frame.size
    var captured: Result<CGImage, Error>?
    Task { @MainActor in
        do {
            let content = try await SCShareableContent.currentProcess
            guard let target = content.windows.first(where: { $0.windowID == windowID }) else {
                fatalError("The synthetic reader window is unavailable")
            }
            let filter = SCContentFilter(desktopIndependentWindow: target)
            let config = SCStreamConfiguration()
            config.width = Int(size.width)
            config.height = Int(size.height)
            config.showsCursor = false
            config.ignoreShadowsSingleWindow = true
            config.ignoreGlobalClipSingleWindow = true
            captured = .success(try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config))
        } catch {
            captured = .failure(error)
        }
    }
    let deadline = Date().addingTimeInterval(12)
    while captured == nil && Date() < deadline { pump(0.02) }
    guard let captured else { fatalError("Timed out capturing the synthetic reader window") }
    return NSBitmapImageRep(cgImage: try! captured.get())
}

private struct FixtureRGB {
    let red: CGFloat
    let green: CGFloat
    let blue: CGFloat

    var luminance: CGFloat { 0.2126 * red + 0.7152 * green + 0.0722 * blue }
    func distance(from other: Self) -> CGFloat {
        max(abs(red - other.red), abs(green - other.green), abs(blue - other.blue))
    }
}

@available(macOS 14.4, *)
private func checkPDFColors(_ reader: MacPDFReaderController, _ window: NSWindow, select: (MacPDFColorMode) -> Void) {
    let pdf = reader.pdfView
    let page = pdf.currentPage!
    let selection = page.selection(for: (page.string! as NSString).range(of: "2:14 and the nearby words"))!
    let line = selection.bounds(for: page)
    func sample(_ bitmap: NSBitmapImageRep, pagePoint: NSPoint) -> FixtureRGB {
        let point = pdf.convert(pdf.convert(pagePoint, from: page), to: nil)
        let x = Int(point.x * CGFloat(bitmap.pixelsWide) / window.frame.width)
        let y = bitmap.pixelsHigh - 1 - Int(point.y * CGFloat(bitmap.pixelsHigh) / window.frame.height)
        let c = bitmap.colorAt(x: x, y: y)!.usingColorSpace(.sRGB)!
        return FixtureRGB(red: c.redComponent, green: c.greenComponent, blue: c.blueComponent)
    }
    let pageIndex = reader.currentPageIndex
    let scale = pdf.scaleFactor
    var original: [FixtureRGB] = []
    for mode: MacPDFColorMode in [.original, .dark, .warmDark, .original] {
        select(mode)
        check(reader.currentPageIndex == pageIndex && abs(pdf.scaleFactor - scale) < 0.001, "palette moved or zoomed the page")
        if !original.isEmpty {
            check(pdf.currentSelection?.string == selection.string, "changing palette cleared the active PDF selection")
        }
        pdf.clearSelection()
        pump(0.35)
        let bitmap = windowImage(window)
        if let directory = ProcessInfo.processInfo.environment["CLICK_PDF_FIXTURE_SCREENSHOTS"] {
            let url = URL(fileURLWithPath: directory).appendingPathComponent("\(mode.rawValue).png")
            try! bitmap.representation(using: .png, properties: [:])!.write(to: url)
        }
        let paper = sample(bitmap, pagePoint: NSPoint(x: 450, y: 540))
        let vector = sample(bitmap, pagePoint: NSPoint(x: 100, y: 470))
        let blue = sample(bitmap, pagePoint: NSPoint(x: 230, y: 475))
        let orange = sample(bitmap, pagePoint: NSPoint(x: 290, y: 475))
        var textPixels: [FixtureRGB] = []
        for y in stride(from: line.minY, to: line.maxY, by: 1) {
            for x in stride(from: line.minX, to: line.maxX, by: 1) {
                textPixels.append(sample(bitmap, pagePoint: NSPoint(x: x, y: y)))
            }
        }
        // Sort glyph pixels by contrast to the surrounding paper and skip a few outliers.
        let ink = textPixels.sorted { abs($0.luminance - paper.luminance) > abs($1.luminance - paper.luminance) }[10]
        let colors = [paper, ink, vector, blue, orange]
        if mode == .original {
            check(paper.luminance > 0.9 && ink.luminance < 0.15, "original paper/ink: \(paper), \(ink)")
            if original.isEmpty { original = colors } else {
                check(zip(colors, original).allSatisfy { $0.distance(from: $1) < 0.025 }, "original colors not restored")
            }
        } else {
            check(paper.luminance < 0.22 && ink.luminance - paper.luminance > 0.45,
                  "dark paper and readable glyphs missing for \(mode): \(paper), \(ink)")
            if mode == .warmDark {
                check(ink.red - ink.blue > 0.10, "warm glyphs are not warm: \(ink)")
            }
        }
        check(vector.green > max(vector.red, vector.blue) + 0.15, "green vector lost its hue: \(vector)")
        check(blue.blue > blue.red + 0.2 && orange.red > orange.blue + 0.2, "embedded image lost its two colors: \(blue), \(orange)")
        pdf.setCurrentSelection(selection, animate: false)
        check(pdf.currentSelection?.string == "2:14 and the nearby words", "selection lost for \(mode)")
        if mode != .original {
            pump()
            let selected = windowImage(window)
            let changed = stride(from: line.minY, to: line.maxY, by: 3).flatMap { y in
                stride(from: line.minX, to: line.maxX, by: 3).map { x -> Bool in
                    let point = NSPoint(x: x, y: y)
                    return sample(bitmap, pagePoint: point).distance(from: sample(selected, pagePoint: point)) > 0.08
                }
            }
            check(changed.filter { $0 }.count > changed.count / 5, "selected text has no visible highlight in \(mode)")
        }
        print("Window pixels \(mode): paper \(paper), ink \(ink), vector \(vector), image \(blue), \(orange)")
    }
    pdf.clearSelection()
}

private extension MacPDFReaderController {
    func checkSelection(at y: Int) {
        let page = pdfView.currentPage!
        let text = "The reader on page 1 at \(y)."
        let range = (page.string! as NSString).range(of: text)
        check(range.location != NSNotFound, "synthetic line missing")
        let selection = page.selection(for: range)!
        pdfView.setCurrentSelection(selection, animate: false)
        pump()
        view.layoutSubtreeIfNeeded()
        let rect = view.convert(pdfView.convert(selection.bounds(for: page), from: page), from: pdfView)
        check(!actionBar.isHidden && view.bounds.contains(actionBar.frame), "toolbar outside viewport at \(y): \(actionBar.frame)")
        let gap = max(actionBar.frame.minY - rect.maxY, rect.minY - actionBar.frame.maxY)
        check(gap >= -1 && gap <= 8, "toolbar gap \(gap) at \(y)")
        var received = ""
        if y == 210 {
            onNote = { received = $0.sourceText }
            noteButton.performClick(nil)
        } else {
            onToggleHighlight = { received = $0.sourceText }
            highlightButton.performClick(nil)
        }
        check(received == text, "wrong annotation target")
    }
}

private extension LocalReaderSpeech {
    func verifyPlayback(_ text: String, chinese: Bool) {
        var message = ""
        let report: (String) -> Void = { message = $0 }
        speak(text, chinese: chinese, status: report)
        let generating = synthesis
        speak(text, chinese: chinese, status: report)
        check(generating != nil && generating === synthesis, "pending repeat should coalesce")
        let timeout = Date().addingTimeInterval(30)
        while pendingKey != nil && Date() < timeout { pump(0.02) }
        check(player?.isPlaying == true && message.contains("Kokoro"), "did not play natural audio: \(message)")
        speak(text, chinese: chinese, status: report)
        check(player?.isPlaying == true && message.contains("重播"), "replay during audio failed")
        let end = Date().addingTimeInterval((player?.duration ?? 3) + 1)
        while player?.isPlaying == true && Date() < end { pump(0.03) }
        check(player?.isPlaying == false, "playback did not finish")
        speak(text, chinese: chinese, status: report)
        check(player?.isPlaying == true && synthesis == nil, "replay after EOF failed")
    }
}

private extension AppDelegate {
    func choosePDFPalette(_ mode: MacPDFColorMode) {
        var settings: NSMenu?
        let observer = NotificationCenter.default.addObserver(forName: NSMenu.didBeginTrackingNotification,
                                                              object: nil, queue: nil) { notification in
            guard let menu = notification.object as? NSMenu, menu.title == "阅读设置" else { return }
            settings = menu
            RunLoop.main.perform(inModes: [.eventTracking, .common]) { menu.cancelTrackingWithoutAnimation() }
        }
        settingsButton.performClick(nil)
        NotificationCenter.default.removeObserver(observer)
        guard let settings, let item = settings.item(withTitle: mode.title) else { fatalError("palette missing in 排版") }
        let marked = MacPDFColorMode.allCases.filter { settings.item(withTitle: $0.title)?.state == .on }
        check(marked == [pdfReader.colorMode], "wrong palette is marked in 排版")
        settings.performActionForItem(at: settings.index(of: item))
        check(pdfReader.colorMode == mode && UserDefaults.standard.string(forKey: MacPDFColorMode.preferenceKey) == mode.rawValue,
              "palette menu failed to apply and save \(mode)")
    }

    func checkReaderTitlebar(file: URL) {
        buildWindow()
        defer { window.orderOut(nil) }
        hideMainLibraryForReading()
        isPDFReadingMode = true
        pdfAreaButton.isHidden = false
        pdfReader.view.isHidden = false
        webView.isHidden = true
        comicReader.webView.isHidden = true
        window.orderBack(nil)
        check(window.titlebarAccessoryViewControllers.contains(readerTitlebarAccessory), "missing reader titlebar accessory")
        let buttons = [libraryButton, contentsButton, notesButton, pdfAreaButton, settingsButton, readerMoreButton]
        for width in [900, 340, 900] {
            window.setContentSize(NSSize(width: width, height: 630))
            pump()
            window.contentView!.layoutSubtreeIfNeeded()
            for content in [webView as NSView, pdfReader.view, comicReader.webView as NSView] {
                let top = content.convert(content.bounds, to: nil).maxY
                check(abs(top - window.contentLayoutRect.maxY) < 1, "reader top \(top) vs AppKit content \(window.contentLayoutRect) at \(width)")
            }
            let trafficLight = window.standardWindowButton(.zoomButton)!
            let rightEdge = trafficLight.convert(trafficLight.bounds, to: nil).maxX
            for button in buttons {
                let rect = button.convert(button.bounds, to: nil)
                check(button.isDescendant(of: readerTitlebarAccessory.view) && !button.isHiddenOrHasHiddenAncestor, "unavailable \(button.accessibilityLabel() ?? "button")")
                check(rect.minY >= window.contentLayoutRect.maxY - 1 && rect.minX > rightEdge && rect.maxX <= window.frame.width + 1,
                      "clipped or overlapping titlebar control \(rect) at width \(width)")
            }
        }
        pdfAreaButton.performClick(nil)
        check(pdfReader.pdfView.areaSelectionMode, "titlebar area selection did not turn on")
        pdfAreaButton.performClick(nil)
        check(!pdfReader.pdfView.areaSelectionMode, "titlebar area selection did not turn off")

        check(pdfReader.load(url: file, mode: .single, viewportWidth: 900), "synthetic PDF titlebar load")
        if #available(macOS 14.4, *) {
            let previous = UserDefaults.standard.string(forKey: MacPDFColorMode.preferenceKey)
            defer { UserDefaults.standard.set(previous, forKey: MacPDFColorMode.preferenceKey) }
            checkPDFColors(pdfReader, window, select: choosePDFPalette)
        }
        revealMainLibraryAfterFailedOpen(from: libraryHomeWebView)
        check(!window.titlebarAccessoryViewControllers.contains(readerTitlebarAccessory), "reader controls visible over library")
        hideMainLibraryForReading()
        check(window.titlebarAccessoryViewControllers.contains(readerTitlebarAccessory), "titlebar missing when returning to reading")
        print("Reading controls use the system titlebar at 340 and 900 points, area selection toggles, and the library hides the accessory")
    }

    func checkWordSheet(on host: NSWindow) {
        window = host
        showLookupAlert(bookID: "fixture", word: "bridegroom", sentence: "The bridegroom arrived.", sentenceIndex: "1", payload: nil)
        pump()
        guard let sheet = wordLookupPopover, sheet.isShown, !sheet.animates, let root = sheet.contentViewController?.view else { fatalError("word card missing") }
        func descendants(_ view: NSView) -> [NSView] { [view] + view.subviews.flatMap(descendants) }
        let controls = descendants(root)
        guard let word = controls.compactMap({ $0 as? LookupWordButton }).first else { fatalError("missing replay button") }
        check(word.attributedTitle.string == "bridegroom", "show the original spelling")
        check(controls.compactMap { $0 as? NSTextField }.contains { $0.stringValue == "bride（新娘） + groom（新郎）" }, "each gloss must be visible beside its constituent without an extra click")
        check(controls.compactMap { $0 as? NSTextField }.contains { $0.stringValue.hasPrefix("美 /") }, "missing IPA on word card")
        let timeout = Date().addingTimeInterval(30)
        while !statusLabel.stringValue.contains("Kokoro") && Date() < timeout { pump(0.02) }
        check(statusLabel.stringValue.contains("Kokoro"), "automatic word playback")
        word.performClick(nil)
        check(statusLabel.stringValue.contains("重播"), "actual word button must replay")
        pump(1.8)
        word.performClick(nil)
        check(statusLabel.stringValue.contains("重播"), "same sheet must retain its action target")
        sheet.close()
        pump()
        print("Word sheet displayed IPA, autoplayed, and replayed twice through its visible button")
    }
}

private func checkEPUBToolbar() {
    let config = WKWebViewConfiguration()
    config.userContentController.addUserScript(WKUserScript(source: AppDelegate.readerScript, injectionTime: .atDocumentEnd, forMainFrameOnly: true))
    let host = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 760, height: 620),
                        styleMask: [.titled], backing: .buffered, defer: false)
    let web = WKWebView(frame: host.contentView!.bounds, configuration: config)
    host.contentView = web
    host.orderBack(nil)
    let paragraph = String(repeating: "The reader selects words across several lines ", count: 11) + "."
    web.loadHTMLString("<html><body><p>First paragraph.</p><p>\(paragraph)</p></body></html>", baseURL: nil)
    func evaluate(_ code: String) -> Any? {
        var result: Any?
        var done = false
        web.evaluateJavaScript(code) { value, error in
            if let error { fatalError(error.localizedDescription) }
            result = value
            done = true
        }
        let timeout = Date().addingTimeInterval(5)
        while !done && Date() < timeout { pump(0.01) }
        check(done, "WebKit evaluation timed out")
        return result
    }
    let timeout = Date().addingTimeInterval(10)
    while evaluate("!!document.querySelector('.sr-sentence')") as? Bool != true && Date() < timeout { pump() }
    check(evaluate("""
    (() => {
      const sentence = [...document.querySelectorAll('.sr-sentence')].find(e => e.textContent.includes('several lines'));
      if (!sentence) return false;
      const range = document.createRange();
      range.selectNodeContents(sentence);
      const lines = [...range.getClientRects()].filter(r => r.width > 1 && r.height > 1 && r.left >= 0 && r.right <= innerWidth + 1 && r.top >= 0 && r.bottom < innerHeight - 60);
      if (lines.length < 3) return false;
      const start = lines[0], end = lines[lines.length - 1];
      function mouse(name, x, y, buttons) {
        sentence.dispatchEvent(new MouseEvent(name, {bubbles:true, clientX:x, clientY:y, button:0, buttons}));
      }
      mouse('mousedown',start.left + 2,start.top + 2,1);
      getSelection().removeAllRanges(); getSelection().addRange(range);
      mouse('mousemove',end.left + 4,end.top + 2,1);
      mouse('mouseup',end.left + 4,end.top + 2,0);
      window.testEnd = {top:end.top, bottom:end.bottom};
      return true;
    })()
    """) as? Bool == true, "cannot construct a multiline EPUB selection")
    pump(0.5)
    let gap = evaluate("""
    (() => {
      const bar = document.querySelector('#sr-selection-action-bar.sr-visible');
      if (!bar) return -1000;
      const r = bar.getBoundingClientRect();
      return Math.max(testEnd.top-r.bottom, r.top-testEnd.bottom);
    })()
    """) as? Double ?? -1000
    check(gap >= -2 && gap <= 9, "EPUB toolbar gap at drag endpoint: \(gap)")
    print("EPUB WebKit multiline selection toolbar stayed beside the drag endpoint")
}

@main
private enum PDFInteractionRegression {
    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        ClickPDFView().checkWordsBesideRatio()
        for (word, expected) in [("Bridegroom", "bride（新娘） + groom（新郎）"),
                                 ("bridegrooms", "groom（新郎） + -s（"), ("toothbrush", "brush（刷子）"),
                                 ("sunflower", "sun（太阳）"), ("newspapers", "paper（纸）"),
                                 ("bridegroom’s", "'s（所有格）"), ("transport", "port（携带）"),
                                 ("unbelievable", "believe（相信） + -able（能……的）")] {
            let parts = LookupWordParts.analysis(for: word)
            check(LookupWordParts.breakdown(parts).contains(expected), "missing gloss: " + word)
        }
        check(LookupWordParts.analysis(for: "carpet").isEmpty, "avoid a false compound")
        let temp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try! FileManager.default.createDirectory(at: temp, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: temp) }
        let file = temp.appendingPathComponent("sample.pdf")
        createPDF(at: file)
        AppDelegate().checkReaderTitlebar(file: file)
        let reader = MacPDFReaderController()
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 900, height: 700),
                              styleMask: [.titled, .resizable], backing: .buffered, defer: false)
        window.contentView = reader.view
        window.orderBack(nil)
        check(reader.load(url: file, mode: .single, viewportWidth: 900), "PDF load")
        pump()
        let pdf = reader.pdfView
        check(!pdf.enableDataDetectors, "time detector re-enabled by document assignment")
        let page = pdf.currentPage!
        let aroundTime = "2:14 and the nearby words"
        let selected = page.selection(for: (page.string! as NSString).range(of: aroundTime))!
        pdf.setCurrentSelection(selected, animate: false)
        check(pdf.currentSelection?.string == aroundTime, "time blocked text selection")
        pdf.clearSelection()
        reader.restore(locator: ["page_index": 0, "scale_factor": 0.12])
        func assertFit(_ mode: MacPDFFit) {
            let rect = pdf.convert(page.bounds(for: .cropBox), from: page)
            let padding = pdf.pageBreakMargins
            let error = mode == .height
                ? rect.height + padding.top + padding.bottom - pdf.bounds.height
                : rect.width + padding.left + padding.right - pdf.bounds.width
            check(abs(error) < 2, "incorrect fit \(mode): \(error)")
        }
        assertFit(.height)
        reader.setFitMode(.width)
        assertFit(.width)
        window.setContentSize(NSSize(width: 820, height: 640))
        pump()
        assertFit(.width)
        reader.setFitMode(.height)
        assertFit(.height)
        print("Time and adjacent text selected; fit height, fit width, resize and legacy locator passed")
        check(window.makeFirstResponder(reader.pdfView), "PDF focus")
        func arrow(_ code: UInt16, _ flags: NSEvent.ModifierFlags = []) -> Bool {
            let text = code == 124 ? "\u{f703}" : "\u{f702}"
            let key = NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: flags,
                                       timestamp: 0, windowNumber: window.windowNumber, context: nil,
                                       characters: text, charactersIgnoringModifiers: text, isARepeat: false, keyCode: code)!
            let handled = reader.handlePageKey(key)
            pump()
            return handled
        }
        for mode: MacPDFPageMode in [.single, .double, .automatic, .continuous] {
            reader.setPageMode(mode)
            reader.goTo(pageIndex: 0)
            pump()
            check(arrow(123) && reader.currentPageIndex == 0, "left boundary")
            let first = reader.currentPageIndex
            check(arrow(124) && reader.currentPageIndex > first, "right key in \(mode)")
            let second = reader.currentPageIndex
            check(arrow(124) && reader.currentPageIndex > second, "second right key in \(mode): \(second)")
            check(arrow(123) && reader.currentPageIndex == second, "left key in \(mode)")
            check(!arrow(124, .shift), "shift-selection must survive")
        }
        reader.setPageMode(.single)
        reader.goTo(pageIndex: 0)
        pump()
        for y in [24, 210, 560, 750] { reader.checkSelection(at: y) }
        let field = NSTextField(frame: .init(x: 0, y: 0, width: 80, height: 20))
        reader.view.addSubview(field)
        window.makeFirstResponder(field)
        check(!arrow(124), "arrow in editor")
        print("PDF single/spread/continuous keys, editable focus, selection geometry and actions passed")
        checkEPUBToolbar()
        if CommandLine.arguments.count == 2 {
            let runtime = URL(fileURLWithPath: CommandLine.arguments[1])
            let index = runtime.appendingPathComponent("pronunciation.sqlite")
            for word in ["reader", "believing", "sanctification", "read"] {
                check(LookupPronunciation.label(word: word, dictionary: nil, index: index).hasPrefix("美 /"), "IPA: \(word)")
            }
            let speech = LocalReaderSpeech(runtime: runtime)
            speech.verifyPlayback("Reader", chinese: false)
            speech.verifyPlayback("这是中文朗读测试。", chinese: true)
            speech.stop()
            AppDelegate().checkWordSheet(on: window)
            print("Offline IPA, English and Mandarin synthesis, and repeated AVAudioPlayer playback passed")
        }
    }
}
