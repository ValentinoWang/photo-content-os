import AppKit
import ApplicationServices
import Carbon
import CoreGraphics
import Darwin
import Foundation
import ImageIO
import UniformTypeIdentifiers

var isQuietMode = false

func onMain<T>(_ work: () -> T) -> T {
    if Thread.isMainThread {
        return work()
    }
    return DispatchQueue.main.sync(execute: work)
}

enum FocusVerdict: String, Equatable {
    case stolen = "stolen"
    case notStolen = "not_stolen"
    case blind = "blind"
}

struct FrontmostSnapshot: Equatable {
    let workspacePID: pid_t?
    let topWindowPID: pid_t?
}

func normalizePath(_ raw: String) -> String {
    let expanded = (raw as NSString).expandingTildeInPath
    return URL(fileURLWithPath: expanded).resolvingSymlinksInPath().path
}

func pathMatchesApp(_ candidatePath: String?, appPath: String) -> Bool {
    guard let candidatePath = candidatePath, !candidatePath.isEmpty, !appPath.isEmpty else {
        return false
    }
    let normApp = normalizePath(appPath)
    let normCand = normalizePath(candidatePath)
    if normCand == normApp { return true }
    if normApp.hasSuffix(".app") && normCand.hasPrefix(normApp + "/") {
        return true
    }
    return false
}

/// Pure verdict: given before/after frontmost snapshots, pre-launch process map, current process map,
/// and target app path, return whether a newly launched instance of that app stole focus.
func judgeFocusChange(
    before: FrontmostSnapshot,
    after: FrontmostSnapshot,
    beforeProcesses: [pid_t: String],
    currentProcesses: [pid_t: String],
    appPath: String
) -> FocusVerdict {
    guard before.workspacePID != nil,
          before.topWindowPID != nil,
          let afterWS = after.workspacePID,
          let afterWin = after.topWindowPID else {
        return .blind
    }

    func isNewTarget(_ pid: pid_t) -> Bool {
        if beforeProcesses.keys.contains(pid) {
            return false
        }
        return pathMatchesApp(currentProcesses[pid], appPath: appPath)
    }

    if (afterWS != before.workspacePID && isNewTarget(afterWS))
        || (afterWin != before.topWindowPID && isNewTarget(afterWin)) {
        return .stolen
    }
    if isNewTarget(afterWS) || isNewTarget(afterWin) {
        return .stolen
    }
    return .notStolen
}

let quietUserIdleThresholdSec: Double = 60.0

struct UserIdleVerdict: Equatable {
    let isIdle: Bool
    let secondsSinceLastInput: Double?
    let detail: String
}

/// Pure function: given seconds elapsed since each input event type (`nil` means unreadable),
/// take the most recent event and decide whether quiet mode may launch Concat (>= thresholdSec).
func judgeUserIdle(
    _ samples: [Double?],
    thresholdSec: Double = quietUserIdleThresholdSec
) -> UserIdleVerdict {
    var earliest: Double? = nil
    for raw in samples {
        guard let value = raw, value.isFinite, value >= 0 else {
            return UserIdleVerdict(
                isIdle: false,
                secondsSinceLastInput: nil,
                detail: "读不到最近键盘鼠标活动时间，不启动"
            )
        }
        if let cur = earliest {
            earliest = min(cur, value)
        } else {
            earliest = value
        }
    }
    guard let elapsed = earliest else {
        return UserIdleVerdict(
            isIdle: false,
            secondsSinceLastInput: nil,
            detail: "读不到最近键盘鼠标活动时间，不启动"
        )
    }
    let secs = Int(floor(elapsed))
    if elapsed >= thresholdSec {
        return UserIdleVerdict(
            isIdle: true,
            secondsSinceLastInput: elapsed,
            detail: "用户最近 \(secs) 秒没动过键盘鼠标"
        )
    }
    return UserIdleVerdict(
        isIdle: false,
        secondsSinceLastInput: elapsed,
        detail: "用户 \(secs) 秒前动过键盘鼠标（需闲置满 \(Int(thresholdSec)) 秒）"
    )
}

func readUserIdleVerdict(thresholdSec: Double = quietUserIdleThresholdSec) -> UserIdleVerdict {
    let eventTypes: [CGEventType] = [
        .keyDown,
        .keyUp,
        .flagsChanged,
        .mouseMoved,
        .leftMouseDown,
        .leftMouseUp,
        .leftMouseDragged,
        .rightMouseDown,
        .rightMouseUp,
        .rightMouseDragged,
        .otherMouseDown,
        .otherMouseUp,
        .otherMouseDragged,
        .scrollWheel,
    ]
    let samples: [Double?] = eventTypes.map { eventType in
        let secs = CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: eventType)
        return (secs.isFinite && secs >= 0) ? secs : nil
    }
    return judgeUserIdle(samples, thresholdSec: thresholdSec)
}

func extractFatalLine(from text: String) -> String? {
    var lastFatal: String? = nil
    for rawLine in text.split(whereSeparator: { $0 == "\n" || $0 == "\r" }) {
        let trimmed = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.contains("FATAL") {
            lastFatal = String(trimmed.prefix(500))
        }
    }
    return lastFatal
}

func readFatalCrashLine(logDir: URL, portableDir: URL? = nil) -> String? {
    var candidates: [URL] = [
        logDir.appendingPathComponent("concat.stderr.log"),
        logDir.appendingPathComponent("concat.stdout.log"),
    ]
    if let pDir = portableDir {
        let fm = FileManager.default
        if let enumerator = fm.enumerator(
            at: pDir,
            includingPropertiesForKeys: [.contentModificationDateKey, .isRegularFileKey],
            options: [.skipsHiddenFiles]
        ) {
            var portableLogs: [(Date, URL)] = []
            for case let fileURL as URL in enumerator {
                let ext = fileURL.pathExtension.lowercased()
                if ext == "log" || ext == "txt" {
                    let vals = try? fileURL.resourceValues(forKeys: [.contentModificationDateKey, .isRegularFileKey])
                    if vals?.isRegularFile == true {
                        portableLogs.append((vals?.contentModificationDate ?? .distantPast, fileURL))
                    }
                }
            }
            portableLogs.sort { $0.0 > $1.0 }
            for (_, url) in portableLogs.prefix(3) {
                candidates.append(url)
            }
        }
    }
    for url in candidates {
        guard let data = try? Data(contentsOf: url), !data.isEmpty else { continue }
        let text = String(decoding: data, as: UTF8.self)
        if let line = extractFatalLine(from: text) {
            return line
        }
    }
    return nil
}

func stripLocalPaths(from line: String) -> String {
    var text = line
    let home = NSHomeDirectory()
    if !home.isEmpty && home != "/" {
        text = text.replacingOccurrences(of: home, with: "/__HOME__")
    }
    let patterns = [
        #"file://[^\s"'<>()\[\]{},;:]+"#,
        #"(?:(?<=^)|(?<=[\s"'(\[=:,;]))(?:/__HOME__|~)(?:/[^\s"'<>()\[\]{},;:]+)?"#,
        #"(?:(?<=^)|(?<=[\s"'(\[=:,;]))/(?!/)(?:Users|private|var|tmp|Applications|Volumes|Library|System|opt|home|root|etc|usr)(?:/[^\s"'<>()\[\]{},;:]+)?"#,
        #"(?:(?<=^)|(?<=[\s"'(\[=:,;]))/(?!/)(?:[^\s"'<>()\[\]{},;:/]+/)+[^\s"'<>()\[\]{},;:/]*"#,
    ]
    for pattern in patterns {
        if let regex = try? NSRegularExpression(pattern: pattern, options: []) {
            let range = NSRange(text.startIndex..<text.endIndex, in: text)
            text = regex.stringByReplacingMatches(in: text, options: [], range: range, withTemplate: "<path>")
        }
    }
    return text
}

func extractLogTailLines(from text: String, count: Int = 3) -> [String] {
    guard count > 0 else { return [] }
    let lines = text
        .split(whereSeparator: { $0 == "\n" || $0 == "\r" })
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }
    return lines.suffix(count).map { stripLocalPaths(from: String($0.prefix(500))) }
}

func readLogTailLines(logDir: URL, portableDir: URL? = nil, count: Int = 3) -> [String] {
    var candidates: [URL] = [
        logDir.appendingPathComponent("concat.stderr.log"),
        logDir.appendingPathComponent("concat.stdout.log"),
    ]
    if let pDir = portableDir {
        let fm = FileManager.default
        if let enumerator = fm.enumerator(
            at: pDir,
            includingPropertiesForKeys: [.contentModificationDateKey, .isRegularFileKey],
            options: [.skipsHiddenFiles]
        ) {
            var portableLogs: [(Date, URL)] = []
            for case let fileURL as URL in enumerator {
                let ext = fileURL.pathExtension.lowercased()
                if ext == "log" || ext == "txt" {
                    let vals = try? fileURL.resourceValues(forKeys: [.contentModificationDateKey, .isRegularFileKey])
                    if vals?.isRegularFile == true {
                        portableLogs.append((vals?.contentModificationDate ?? .distantPast, fileURL))
                    }
                }
            }
            portableLogs.sort { $0.0 > $1.0 }
            for (_, url) in portableLogs.prefix(3) {
                candidates.append(url)
            }
        }
    }
    for url in candidates {
        guard let data = try? Data(contentsOf: url), !data.isEmpty else { continue }
        let text = String(decoding: data, as: UTF8.self)
        let tail = extractLogTailLines(from: text, count: count)
        if !tail.isEmpty {
            return tail
        }
    }
    return []
}

struct CGWindowCandidate: Equatable {
    let windowID: CGWindowID
    let ownerPID: pid_t
    let layer: Int
    let bounds: CGRect
    let isOnscreen: Bool
    let alpha: Double
}

func parseCGWindowCandidates(_ rawList: [[String: Any]]) -> [CGWindowCandidate] {
    var out: [CGWindowCandidate] = []
    out.reserveCapacity(rawList.count)
    for entry in rawList {
        guard let ownerPID = (entry[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value,
              ownerPID > 0 else {
            continue
        }
        let wid = CGWindowID((entry[kCGWindowNumber as String] as? NSNumber)?.uint32Value ?? 0)
        let layer = (entry[kCGWindowLayer as String] as? NSNumber)?.intValue ?? -1
        let bounds: CGRect
        if let dict = entry[kCGWindowBounds as String] as? [String: Any],
           let rect = CGRect(dictionaryRepresentation: dict as CFDictionary) {
            bounds = rect
        } else {
            bounds = .zero
        }
        let isOnscreen = (entry[kCGWindowIsOnscreen as String] as? NSNumber)?.boolValue ?? false
        let alpha = (entry[kCGWindowAlpha as String] as? NSNumber)?.doubleValue ?? 0.0
        out.append(CGWindowCandidate(
            windowID: wid,
            ownerPID: ownerPID,
            layer: layer,
            bounds: bounds,
            isOnscreen: isOnscreen,
            alpha: alpha
        ))
    }
    return out
}

/// Pure function: choose the primary window for `pid` from CGWindowList entries.
/// Filters to matching `ownerPID` and `layer == 0`, picking the candidate with the largest area.
/// When `appHidden` is true, accepts any positive-sized layer-0 window without the 300x200 floor;
/// when `appHidden` is false, requires `width >= minWidth` and `height >= minHeight`.
func selectPrimaryCGWindow(
    from windows: [CGWindowCandidate],
    pid: pid_t,
    minWidth: CGFloat = 300.0,
    minHeight: CGFloat = 200.0,
    appHidden: Bool = false
) -> CGWindowCandidate? {
    guard pid > 0 else { return nil }
    var best: CGWindowCandidate? = nil
    var bestArea: CGFloat = -1.0
    for win in windows {
        guard win.ownerPID == pid,
              win.windowID > 0,
              win.layer == 0,
              win.bounds.width > 0,
              win.bounds.height > 0 else {
            continue
        }
        if !appHidden {
            guard win.bounds.width >= minWidth,
                  win.bounds.height >= minHeight else {
                continue
            }
        }
        let area = win.bounds.width * win.bounds.height
        if best == nil || area > bestArea {
            best = win
            bestArea = area
        }
    }
    return best
}

func allCGWindows() -> [CGWindowCandidate]? {
    guard let list = CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as? [[String: Any]] else {
        return nil
    }
    return parseCGWindowCandidates(list)
}

func primaryCGWindow(for pid: pid_t, appHidden: Bool = false) -> CGWindowCandidate? {
    guard let list = allCGWindows() else { return nil }
    return selectPrimaryCGWindow(from: list, pid: pid, appHidden: appHidden)
}

func isAppHidden(pid: pid_t) -> Bool {
    guard pid > 0 else { return false }
    if let hidden = onMain({ NSRunningApplication(processIdentifier: pid)?.isHidden }) {
        return hidden
    }
    let appEl = AXUIElementCreateApplication(pid)
    var hiddenRef: CFTypeRef?
    if AXUIElementCopyAttributeValue(appEl, kAXHiddenAttribute as CFString, &hiddenRef) == .success,
       let hidden = hiddenRef as? Bool {
        return hidden
    }
    return false
}

let concatMinMainWindowWidth: CGFloat = 900.0
let concatMinMainWindowHeight: CGFloat = 560.0

struct AXWindowSnapshot: Equatable {
    let subrole: String
    let width: CGFloat
    let height: CGFloat
    let buttonTitles: [String]
}

enum WindowInspectionDecision: Equatable {
    case mainWindow(windowIndex: Int)
    case pressReopenCancel(windowIndex: Int, buttonIndex: Int)
    case dialogBlocking(windowIndex: Int)
    case keepWaiting
}

/// Pure function: returns the index of "Don't Reopen" / "Don’t Reopen" / "不重新打开"
/// ONLY when there are exactly 2 buttons matching the macOS reopen prompt pair.
func matchReopenPromptCancelButtonIndex(_ buttonTitles: [String]) -> Int? {
    guard buttonTitles.count == 2 else { return nil }
    let trimmed = buttonTitles.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
    let b0 = trimmed[0]
    let b1 = trimmed[1]
    func isEnglishCancel(_ s: String) -> Bool {
        return s == "Don\u{2019}t Reopen" || s == "Don't Reopen"
    }
    if b0 == "Reopen" && isEnglishCancel(b1) { return 1 }
    if b1 == "Reopen" && isEnglishCancel(b0) { return 0 }
    if b0 == "重新打开" && b1 == "不重新打开" { return 1 }
    if b1 == "重新打开" && b0 == "不重新打开" { return 0 }
    return nil
}

/// Pure function: selects the largest AXStandardWindow meeting Concat's minimum dimensions (900x560).
func selectMainAXWindowIndex(
    _ windows: [AXWindowSnapshot],
    minWidth: CGFloat = concatMinMainWindowWidth,
    minHeight: CGFloat = concatMinMainWindowHeight
) -> Int? {
    var bestIdx: Int? = nil
    var bestArea: CGFloat = -1.0
    for (idx, win) in windows.enumerated() {
        if win.subrole == "AXStandardWindow",
           win.width >= minWidth,
           win.height >= minHeight {
            let area = win.width * win.height
            if bestIdx == nil || area > bestArea {
                bestIdx = idx
                bestArea = area
            }
        }
    }
    return bestIdx
}

/// Pure function: given AX windows' subroles, sizes, and button titles, decides whether
/// to press the reopen-cancel button, stop for a blocking dialog, pick the main window, or keep waiting.
func classifyAXWindows(
    _ windows: [AXWindowSnapshot],
    minWidth: CGFloat = concatMinMainWindowWidth,
    minHeight: CGFloat = concatMinMainWindowHeight
) -> WindowInspectionDecision {
    for (idx, win) in windows.enumerated() {
        if win.subrole == "AXDialog",
           let cancelBtnIdx = matchReopenPromptCancelButtonIndex(win.buttonTitles) {
            return .pressReopenCancel(windowIndex: idx, buttonIndex: cancelBtnIdx)
        }
    }
    for (idx, win) in windows.enumerated() {
        if win.subrole == "AXDialog", !win.buttonTitles.isEmpty {
            return .dialogBlocking(windowIndex: idx)
        }
    }
    if let mainIdx = selectMainAXWindowIndex(windows, minWidth: minWidth, minHeight: minHeight) {
        return .mainWindow(windowIndex: mainIdx)
    }
    return .keepWaiting
}

enum WindowPlacement: String, Equatable {
    case otherSpace = "other_space"
    case offscreen = "offscreen"
    case visible = "visible"
}

/// Pure function: classify post-unhide placement from CG on-screen bounds, cached AX frame, and screens.
func classifyWindowPlacement(
    onScreenBounds: [CGRect],
    windowFrame: CGRect?,
    screens: [CGRect]
) -> WindowPlacement? {
    if isWindowVisiblyOnAnyScreen(onScreenBounds: onScreenBounds, screens: screens) {
        return .visible
    }
    guard let rect = windowFrame, rect.width > 0, rect.height > 0 else {
        return nil
    }
    if !screens.isEmpty && !windowOverlapsAnyScreen(rect, screens: screens) {
        return .offscreen
    }
    return .otherSpace
}

/// Pure function: returns true when a window becomes visible mid-check and probing must stop.
func shouldStopForMidRunPlacement(
    onScreenBounds: [CGRect],
    windowFrame: CGRect?,
    screens: [CGRect]
) -> Bool {
    return classifyWindowPlacement(
        onScreenBounds: onScreenBounds,
        windowFrame: windowFrame,
        screens: screens
    ) == .visible
}

struct AXChildSnapshot: Equatable {
    let role: String
    let frame: CGRect
}

struct EditorBoundsVerdict: Equatable {
    let ok: Bool
    let clipped: Bool
    let underfilled: Bool
    let missingRoot: Bool
    let overflowRightPt: Double?
    let overflowBottomPt: Double?
    let detail: String
}

struct StartupShrinkVerdict: Equatable {
    let ok: Bool
    let shrank: Bool
    let initialWidth: Double
    let initialHeight: Double
    let afterWidth: Double
    let afterHeight: Double
    let deltaWidthPt: Double
    let deltaHeightPt: Double
    let detail: String
}

func formatPtNumber(_ value: Double) -> String {
    let rounded = round(value * 10.0) / 10.0
    if abs(rounded - round(rounded)) < 1e-6 {
        return String(Int(round(rounded)))
    }
    return String(format: "%.1f", rounded)
}

/// Pure function: find the editor root AXGroup among a window's direct first-level children
/// whose top-left sits near (window.minX + 60, window.minY + 56).
func selectEditorRootFrame(
    windowFrame: CGRect,
    directChildren: [AXChildSnapshot],
    expectedLeftPt: CGFloat = 60.0,
    expectedTopPt: CGFloat = 56.0,
    originTolerancePt: CGFloat = 12.0
) -> CGRect? {
    var best: CGRect? = nil
    var bestDist: CGFloat = .greatestFiniteMagnitude
    for child in directChildren {
        guard child.role == "AXGroup",
              child.frame.width > 0,
              child.frame.height > 0 else {
            continue
        }
        let dx = abs((child.frame.minX - windowFrame.minX) - expectedLeftPt)
        let dy = abs((child.frame.minY - windowFrame.minY) - expectedTopPt)
        if dx <= originTolerancePt && dy <= originTolerancePt {
            let dist = dx + dy
            if best == nil || dist < bestDist {
                best = child.frame
                bestDist = dist
            }
        }
    }
    return best
}

/// Pure function: verify the editor root AXGroup's right and bottom edges stay within
/// ±tolerancePt (default 1.0 pt) of the window's right and bottom edges.
func judgeEditorBoundsInWindow(
    windowFrame: CGRect,
    editorRootFrame: CGRect?,
    tolerancePt: Double = 1.0
) -> EditorBoundsVerdict {
    guard let root = editorRootFrame,
          windowFrame.width > 0, windowFrame.height > 0,
          root.width > 0, root.height > 0 else {
        return EditorBoundsVerdict(
            ok: false,
            clipped: false,
            underfilled: false,
            missingRoot: true,
            overflowRightPt: nil,
            overflowBottomPt: nil,
            detail: "找不到剪辑区根节点 AXGroup"
        )
    }
    let overflowRight = round(Double(root.maxX - windowFrame.maxX) * 10.0) / 10.0
    let overflowBottom = round(Double(root.maxY - windowFrame.maxY) * 10.0) / 10.0
    let clipped = overflowRight > tolerancePt || overflowBottom > tolerancePt
    let underfilled = overflowRight < -tolerancePt || overflowBottom < -tolerancePt
    if clipped {
        let rightClip = max(0.0, overflowRight)
        let bottomClip = max(0.0, overflowBottom)
        return EditorBoundsVerdict(
            ok: false,
            clipped: true,
            underfilled: underfilled,
            missingRoot: false,
            overflowRightPt: overflowRight,
            overflowBottomPt: overflowBottom,
            detail: "右边切掉 \(formatPtNumber(rightClip)) 点、底下切掉 \(formatPtNumber(bottomClip)) 点"
        )
    }
    if underfilled {
        let rightShort = max(0.0, -overflowRight)
        let bottomShort = max(0.0, -overflowBottom)
        return EditorBoundsVerdict(
            ok: false,
            clipped: false,
            underfilled: true,
            missingRoot: false,
            overflowRightPt: overflowRight,
            overflowBottomPt: overflowBottom,
            detail: "右边空出 \(formatPtNumber(rightShort)) 点、底下空出 \(formatPtNumber(bottomShort)) 点"
        )
    }
    return EditorBoundsVerdict(
        ok: true,
        clipped: false,
        underfilled: false,
        missingRoot: false,
        overflowRightPt: overflowRight,
        overflowBottomPt: overflowBottom,
        detail: "剪辑区贴合窗口（右边偏差 \(formatPtNumber(overflowRight)) 点、底下偏差 \(formatPtNumber(overflowBottom)) 点）"
    )
}

struct ScreenGeometry: Equatable {
    let frame: CGRect
    let visibleFrame: CGRect
}

/// Pure function: pick the containing screen's Quartz visibleFrame for a window.
func screenVisibleFrameForWindow(_ windowFrame: CGRect, screens: [ScreenGeometry]) -> CGRect? {
    guard !screens.isEmpty else { return nil }
    let center = CGPoint(x: windowFrame.midX, y: windowFrame.midY)
    if let match = screens.first(where: { $0.frame.contains(center) }) {
        return match.visibleFrame
    }
    var bestArea: CGFloat = 0.0
    var bestVisible: CGRect? = nil
    for scr in screens {
        let inter = windowFrame.intersection(scr.frame)
        if !inter.isNull && !inter.isEmpty {
            let area = inter.width * inter.height
            if area > bestArea {
                bestArea = area
                bestVisible = scr.visibleFrame
            }
        }
    }
    return bestVisible ?? screens.first?.visibleFrame
}

/// Pure function: choose window origin before quietResize.
/// When `!isOtherSpace` (offscreen mode), NEVER moves onto any visible screen and keeps `offOrigin`.
/// When `isOtherSpace`, picks an origin inside `visibleFrame` that fits `maxTargetSize` (1600x1000)
/// first, or falls back to the top-left of `visibleFrame` when the screen is smaller.
func chooseQuietResizeOrigin(
    windowFrame: CGRect,
    isOtherSpace: Bool,
    offOrigin: CGPoint,
    visibleFrame: CGRect?,
    maxTargetSize: CGSize = CGSize(width: 1600.0, height: 1000.0)
) -> CGPoint {
    guard isOtherSpace else { return offOrigin }
    guard let vf = visibleFrame, vf.width > 0, vf.height > 0 else { return windowFrame.origin }
    let currentFitsWidth = vf.width >= maxTargetSize.width
        && windowFrame.minX >= vf.minX
        && windowFrame.minX + maxTargetSize.width <= vf.maxX
    let currentFitsHeight = vf.height >= maxTargetSize.height
        && windowFrame.minY >= vf.minY
        && windowFrame.minY + maxTargetSize.height <= vf.maxY
    if currentFitsWidth && currentFitsHeight {
        return windowFrame.origin
    }
    return CGPoint(x: vf.minX, y: vf.minY)
}

struct EditorRootWaitResult: Equatable {
    let found: Bool
    let stable: Bool
    let aborted: Bool
    let frame: CGRect?
    let waitedMs: Int
    let attempts: Int
    let lastSeenSummary: String
}

func rectsNearlyEqual(_ a: CGRect, _ b: CGRect, tolerancePt: CGFloat = 0.5) -> Bool {
    return abs(a.minX - b.minX) <= tolerancePt
        && abs(a.minY - b.minY) <= tolerancePt
        && abs(a.width - b.width) <= tolerancePt
        && abs(a.height - b.height) <= tolerancePt
}

/// Pure polling helper: polls the editor root AXGroup every `pollIntervalMs` (default 100ms)
/// up to `maxWaitMs` (default 3000ms), exiting early once `requiredStableReads` (default 2)
/// consecutive identical non-nil frames are seen.
func waitForEditorRootFrame(
    maxWaitMs: Int = 3000,
    pollIntervalMs: Int = 100,
    requiredStableReads: Int = 2,
    poll: () -> CGRect?,
    shouldAbort: () -> Bool = { false },
    sleepMs: (Int) -> Void = { ms in
        if ms > 0 { usleep(useconds_t(ms) * 1000) }
    },
    nowMs: () -> Int = {
        Int(DispatchTime.now().uptimeNanoseconds / 1_000_000)
    }
) -> EditorRootWaitResult {
    let startMs = nowMs()
    let needStable = max(1, requiredStableReads)
    let interval = max(1, pollIntervalMs)
    let budget = max(0, maxWaitMs)
    var attempts = 0
    var consecutive = 0
    var lastFrame: CGRect? = nil
    var lastNonNilFrame: CGRect? = nil
    var aborted = false

    while true {
        if shouldAbort() {
            aborted = true
            break
        }
        let elapsedBeforeSleep = max(0, nowMs() - startMs)
        if attempts > 0 && elapsedBeforeSleep >= budget {
            break
        }
        let step = min(interval, max(0, budget - elapsedBeforeSleep))
        if step > 0 {
            sleepMs(step)
        }
        if shouldAbort() {
            aborted = true
            break
        }
        attempts += 1
        let current = poll()
        if let cur = current, cur.width > 0, cur.height > 0 {
            if let prev = lastFrame, rectsNearlyEqual(prev, cur) {
                consecutive += 1
            } else {
                consecutive = 1
            }
            lastFrame = cur
            lastNonNilFrame = cur
            if consecutive >= needStable {
                let waited = max(0, nowMs() - startMs)
                return EditorRootWaitResult(
                    found: true,
                    stable: true,
                    aborted: false,
                    frame: cur,
                    waitedMs: waited,
                    attempts: attempts,
                    lastSeenSummary: "读到稳定剪辑区 \(formatPtNumber(Double(cur.width)))×\(formatPtNumber(Double(cur.height)))（等了 \(waited) ms，共读 \(attempts) 次）"
                )
            }
        } else {
            consecutive = 0
            lastFrame = nil
        }
        let elapsedAfterPoll = max(0, nowMs() - startMs)
        if elapsedAfterPoll >= budget {
            break
        }
    }

    let waited = max(0, nowMs() - startMs)
    if aborted {
        return EditorRootWaitResult(
            found: false,
            stable: false,
            aborted: true,
            frame: nil,
            waitedMs: waited,
            attempts: attempts,
            lastSeenSummary: "等待剪辑区时触发安全中止（等了 \(waited) ms，共读 \(attempts) 次）"
        )
    }
    if let finalFrame = lastFrame {
        return EditorRootWaitResult(
            found: true,
            stable: false,
            aborted: false,
            frame: finalFrame,
            waitedMs: waited,
            attempts: attempts,
            lastSeenSummary: "到时前最后一次读到剪辑区 \(formatPtNumber(Double(finalFrame.width)))×\(formatPtNumber(Double(finalFrame.height)))（等了 \(waited) ms，共读 \(attempts) 次）"
        )
    }
    let lastSeenDesc: String
    if let prev = lastNonNilFrame {
        lastSeenDesc = "中间曾读到 \(formatPtNumber(Double(prev.width)))×\(formatPtNumber(Double(prev.height)))，最后一次读到：无"
    } else {
        lastSeenDesc = "最后一次读到：无"
    }
    return EditorRootWaitResult(
        found: false,
        stable: false,
        aborted: false,
        frame: nil,
        waitedMs: waited,
        attempts: attempts,
        lastSeenSummary: "超时未找到剪辑区根节点 AXGroup（等了 \(waited) ms，共读 \(attempts) 次，\(lastSeenDesc)）"
    )
}

enum ResizeSizeStatus: String, Equatable {
    case passed = "过"
    case failed = "没过"
    case untested = "没测到"
}

struct ResizeSizeVerdict: Equatable {
    let requestedWidth: Double
    let requestedHeight: Double
    let actualWidth: Double?
    let actualHeight: Double?
    let status: ResizeSizeStatus
    let tested: Bool
    let screenTooSmall: Bool
    let sizeMatched: Bool
    let boundsVerdict: EditorBoundsVerdict?
    let detail: String
}

/// Pure function: verify actual window size matches requested size within ±tolerancePt (1pt)
/// before judging editor root bounds. Mismatched or screen-too-small sizes are marked "没测到".
func judgeResizeSizeResult(
    requestedSize: CGSize,
    actualWindowFrame: CGRect?,
    editorRootFrame: CGRect?,
    screenVisibleSize: CGSize? = nil,
    tolerancePt: Double = 1.0,
    waitSummary: String? = nil,
    boundsJudge: (CGRect, CGRect?, Double) -> EditorBoundsVerdict = judgeEditorBoundsInWindow
) -> ResizeSizeVerdict {
    let reqW = round(Double(requestedSize.width) * 10.0) / 10.0
    let reqH = round(Double(requestedSize.height) * 10.0) / 10.0
    let reqLabel = "\(formatPtNumber(reqW))×\(formatPtNumber(reqH))"
    let actW = actualWindowFrame.map { round(Double($0.width) * 10.0) / 10.0 }
    let actH = actualWindowFrame.map { round(Double($0.height) * 10.0) / 10.0 }
    let matched: Bool
    if let aw = actW, let ah = actH {
        matched = abs(aw - reqW) <= tolerancePt && abs(ah - reqH) <= tolerancePt
    } else {
        matched = false
    }
    if let avail = screenVisibleSize {
        let availW = round(Double(avail.width) * 10.0) / 10.0
        let availH = round(Double(avail.height) * 10.0) / 10.0
        if (availW + tolerancePt < reqW || availH + tolerancePt < reqH) && !matched {
            let availLabel = "\(formatPtNumber(availW))×\(formatPtNumber(availH))"
            return ResizeSizeVerdict(
                requestedWidth: reqW,
                requestedHeight: reqH,
                actualWidth: actW,
                actualHeight: actH,
                status: .untested,
                tested: false,
                screenTooSmall: true,
                sizeMatched: false,
                boundsVerdict: nil,
                detail: "这块屏幕放不下（要求 \(reqLabel)，屏幕可用 \(availLabel)）"
            )
        }
    }
    guard let actual = actualWindowFrame, let aw = actW, let ah = actH else {
        return ResizeSizeVerdict(
            requestedWidth: reqW,
            requestedHeight: reqH,
            actualWidth: nil,
            actualHeight: nil,
            status: .untested,
            tested: false,
            screenTooSmall: false,
            sizeMatched: false,
            boundsVerdict: nil,
            detail: "没测到（要求 \(reqLabel)，读不到实际窗口大小）"
        )
    }
    if !matched {
        let actLabel = "\(formatPtNumber(aw))×\(formatPtNumber(ah))"
        return ResizeSizeVerdict(
            requestedWidth: reqW,
            requestedHeight: reqH,
            actualWidth: aw,
            actualHeight: ah,
            status: .untested,
            tested: false,
            screenTooSmall: false,
            sizeMatched: false,
            boundsVerdict: nil,
            detail: "没测到（要求 \(reqLabel)，实际 \(actLabel)）"
        )
    }
    let bv = boundsJudge(actual, editorRootFrame, tolerancePt)
    var detail = bv.detail
    if bv.missingRoot, let ws = waitSummary, !ws.isEmpty {
        detail = "\(bv.detail)（\(ws)）"
    }
    return ResizeSizeVerdict(
        requestedWidth: reqW,
        requestedHeight: reqH,
        actualWidth: aw,
        actualHeight: ah,
        status: bv.ok ? .passed : .failed,
        tested: true,
        screenTooSmall: false,
        sizeMatched: true,
        boundsVerdict: bv,
        detail: detail
    )
}

struct QuietResizeOverallVerdict: Equatable {
    let verdict: QuietCheckVerdict
    let testedSizes: [String]
    let untestedSizes: [String]
    let failedSizes: [String]
    let editorBoundsOk: Bool?
    let detail: String
}

/// Pure function: aggregate per-size resize verdicts and auxiliary resize checks into one verdict.
/// - Any tested size failing bounds => `.failed` ("没过")
/// - Zero tested sizes => `.untested` ("没测")
/// - At least one tested size and all tested pass => `.passed` ("过"), listing tested & untested sizes.
func judgeQuietResizeOverall(
    sizeVerdicts: [ResizeSizeVerdict],
    gapFound: Bool = false,
    restoreDiff: Double? = nil,
    maxDeltaPt: Double? = nil,
    clickUntestedInOtherSpace: Bool = true,
    otherSpaceNoClickReason: String = "窗口在另一个桌面，点击送不到",
    captureUnavailable: Bool = false
) -> QuietResizeOverallVerdict {
    func sizeLabel(_ v: ResizeSizeVerdict) -> String {
        return "\(formatPtNumber(v.requestedWidth))×\(formatPtNumber(v.requestedHeight))"
    }
    let testedEntries = sizeVerdicts.filter { $0.tested }
    let untestedEntries = sizeVerdicts.filter { !$0.tested }
    let failedEntries = testedEntries.filter { $0.status == .failed }
    let testedSizes = testedEntries.map(sizeLabel)
    let untestedSizes = untestedEntries.map(sizeLabel)
    let failedSizes = failedEntries.map(sizeLabel)
    let untestedNote: String
    if untestedEntries.isEmpty {
        untestedNote = ""
    } else {
        untestedNote = "；未测 \(untestedEntries.map { "\(sizeLabel($0))：\($0.detail)" }.joined(separator: "、"))"
    }
    if !failedEntries.isEmpty {
        let failText = failedEntries.map { "\(sizeLabel($0))：\($0.detail)" }.joined(separator: "；")
        let restoreText = restoreDiff.map { "，还原差异 \(String(format: "%.4f", $0))" } ?? ""
        return QuietResizeOverallVerdict(
            verdict: .failed,
            testedSizes: testedSizes,
            untestedSizes: untestedSizes,
            failedSizes: failedSizes,
            editorBoundsOk: false,
            detail: "放大缩小未通过（\(failText)，缝隙=\(gapFound)\(restoreText)\(untestedNote)）"
        )
    }
    if testedEntries.isEmpty {
        let reasons = untestedEntries.map { "\(sizeLabel($0))：\($0.detail)" }.joined(separator: "；")
        return QuietResizeOverallVerdict(
            verdict: .untested,
            testedSizes: [],
            untestedSizes: untestedSizes,
            failedSizes: [],
            editorBoundsOk: nil,
            detail: reasons.isEmpty ? "三种大小都没测到" : "三种大小都没测到（\(reasons)）"
        )
    }
    if captureUnavailable {
        return QuietResizeOverallVerdict(
            verdict: .untested,
            testedSizes: testedSizes,
            untestedSizes: untestedSizes,
            failedSizes: [],
            editorBoundsOk: true,
            detail: "缩放截图为空或全黑，没测出放大缩小结果（已测 \(testedSizes.joined(separator: "、"))\(untestedNote)）"
        )
    }
    let restoreOk = restoreDiff.map { $0 <= 0.02 } ?? true
    let clickOk = clickUntestedInOtherSpace ? true : ((maxDeltaPt ?? 999.0) <= 2.0)
    let ok = clickOk && !gapFound && restoreOk
    let testedDesc = testedSizes.joined(separator: "、")
    let restoreText = restoreDiff.map { "，还原差异 \(String(format: "%.4f", $0))" } ?? ""
    let detail: String
    if clickUntestedInOtherSpace {
        detail = ok
            ? "放大缩小通过（已测 \(testedDesc)，无缝隙，剪辑区贴合窗口\(restoreText)\(untestedNote)；\(otherSpaceNoClickReason)）"
            : "放大缩小未通过（已测 \(testedDesc)，缝隙=\(gapFound)\(restoreText)\(untestedNote)；\(otherSpaceNoClickReason)）"
    } else {
        let deltaText = String(format: "%.2f", maxDeltaPt ?? 0.0)
        detail = ok
            ? "放大缩小通过（已测 \(testedDesc)，最大偏差 \(deltaText) 点，无缝隙，剪辑区贴合窗口\(restoreText)\(untestedNote)）"
            : "放大缩小未通过（已测 \(testedDesc)，最大偏差 \(deltaText) 点，缝隙=\(gapFound)\(restoreText)\(untestedNote)）"
    }
    return QuietResizeOverallVerdict(
        verdict: ok ? .passed : .failed,
        testedSizes: testedSizes,
        untestedSizes: untestedSizes,
        failedSizes: failedSizes,
        editorBoundsOk: true,
        detail: detail
    )
}

/// Pure function: compare the main window's size at first recognition against 3 seconds later.
/// Fails if width or height changed by more than `tolerancePt` (default 1.0 pt).
func judgeStartupWindowShrink(
    initialSize: CGSize,
    afterSize: CGSize,
    tolerancePt: Double = 1.0
) -> StartupShrinkVerdict {
    let initW = round(Double(initialSize.width) * 10.0) / 10.0
    let initH = round(Double(initialSize.height) * 10.0) / 10.0
    let afterW = round(Double(afterSize.width) * 10.0) / 10.0
    let afterH = round(Double(afterSize.height) * 10.0) / 10.0
    let deltaW = round((afterW - initW) * 10.0) / 10.0
    let deltaH = round((afterH - initH) * 10.0) / 10.0
    let shrank = deltaW < -tolerancePt || deltaH < -tolerancePt
    let drifted = abs(deltaW) > tolerancePt || abs(deltaH) > tolerancePt
    let ok = !drifted
    let detail: String
    if shrank {
        detail = "启动后窗口自己变小了（\(formatPtNumber(initW))×\(formatPtNumber(initH)) → \(formatPtNumber(afterW))×\(formatPtNumber(afterH))，宽差 \(formatPtNumber(deltaW)) 点、高差 \(formatPtNumber(deltaH)) 点）"
    } else if drifted {
        detail = "启动后窗口大小自己变了（\(formatPtNumber(initW))×\(formatPtNumber(initH)) → \(formatPtNumber(afterW))×\(formatPtNumber(afterH))，宽差 \(formatPtNumber(deltaW)) 点、高差 \(formatPtNumber(deltaH)) 点）"
    } else {
        detail = "启动后 3 秒窗口大小稳定（\(formatPtNumber(initW))×\(formatPtNumber(initH)) → \(formatPtNumber(afterW))×\(formatPtNumber(afterH))）"
    }
    return StartupShrinkVerdict(
        ok: ok,
        shrank: shrank,
        initialWidth: initW,
        initialHeight: initH,
        afterWidth: afterW,
        afterHeight: afterH,
        deltaWidthPt: deltaW,
        deltaHeightPt: deltaH,
        detail: detail
    )
}

func sanitizeDialogText(_ text: String, maxChars: Int = 400) -> String {
    let stripped = stripLocalPaths(from: text).trimmingCharacters(in: .whitespacesAndNewlines)
    return String(stripped.prefix(maxChars))
}

/// Pure function (Rule 1): "on screen" is determined ONLY by CGWindowList on-screen window bounds.
/// AX coordinates overlapping a screen while `onScreenBounds` is empty do NOT count as visible.
func isWindowVisiblyOnAnyScreen(
    onScreenBounds: [CGRect],
    screens: [CGRect]
) -> Bool {
    guard !screens.isEmpty else { return false }
    return onScreenBounds.contains(where: { windowOverlapsAnyScreen($0, screens: screens) })
}

/// Pure action returned by `PostUnhideTracker.step` for each 60ms sample after `unhide()`.
enum PostUnhideStepAction: String, Equatable {
    case ready
    case abortOnScreen
    case moveOffscreen
    case keepWaiting
}

/// Pure state machine (Rules 1, 2, 3 + 3-way placement): tracks post-unhide convergence and visible exposure.
struct PostUnhideTracker {
    let screens: [CGRect]
    let requiredConsecutiveReady: Int
    let maxOnScreenMs: Double
    let minWidth: CGFloat
    let minHeight: CGFloat

    var consecutiveReady: Int = 0
    var consecutivePlacement: WindowPlacement? = nil
    var confirmedPlacement: WindowPlacement? = nil
    var lastPlacement: WindowPlacement? = nil
    var onScreenMs: Double = 0.0
    var everSawAXWindow: Bool = false
    var everReachedMinSize: Bool = false
    var lastAXFrame: CGRect? = nil
    var lastVisibleOnScreen: Bool = false

    init(
        screens: [CGRect],
        requiredConsecutiveReady: Int = 3,
        maxOnScreenMs: Double = 1000.0,
        minWidth: CGFloat = 300.0,
        minHeight: CGFloat = 200.0
    ) {
        self.screens = screens
        self.requiredConsecutiveReady = requiredConsecutiveReady
        self.maxOnScreenMs = maxOnScreenMs
        self.minWidth = minWidth
        self.minHeight = minHeight
    }

    mutating func step(
        axFrame: CGRect?,
        onScreenBounds: [CGRect],
        dtMs: Double
    ) -> PostUnhideStepAction {
        let clampedDt = max(0.0, dtMs)
        let placement = classifyWindowPlacement(
            onScreenBounds: onScreenBounds,
            windowFrame: axFrame,
            screens: screens
        )
        lastPlacement = placement
        let visiblyOnScreen = (placement == .visible)
        lastVisibleOnScreen = visiblyOnScreen
        if visiblyOnScreen {
            onScreenMs += clampedDt
        }
        if let rect = axFrame {
            everSawAXWindow = true
            lastAXFrame = rect
            if rect.width >= minWidth && rect.height >= minHeight {
                everReachedMinSize = true
            }
        }
        if onScreenMs > maxOnScreenMs {
            consecutiveReady = 0
            consecutivePlacement = nil
            confirmedPlacement = .visible
            return .abortOnScreen
        }
        if let rect = axFrame,
           rect.width >= minWidth,
           rect.height >= minHeight,
           (placement == .offscreen || placement == .otherSpace) {
            if consecutivePlacement == placement {
                consecutiveReady += 1
            } else {
                consecutivePlacement = placement
                consecutiveReady = 1
            }
            if consecutiveReady >= requiredConsecutiveReady {
                confirmedPlacement = placement
                return .ready
            }
            return .keepWaiting
        }
        consecutiveReady = 0
        consecutivePlacement = nil
        if axFrame != nil {
            return .moveOffscreen
        }
        return .keepWaiting
    }
}

/// Pure function: confirms a window frame is safely offscreen (and optionally >= minSize).
/// Used as a hard gate before revealing a hidden window and after revealing to verify expansion.
func isFrameConfirmedOffscreen(
    _ frame: CGRect?,
    onScreenBounds: [CGRect],
    screens: [CGRect],
    requireMinSize: Bool = false,
    minWidth: CGFloat = 300.0,
    minHeight: CGFloat = 200.0
) -> Bool {
    guard !screens.isEmpty,
          let rect = frame,
          rect.width > 0,
          rect.height > 0 else {
        return false
    }
    if requireMinSize && (rect.width < minWidth || rect.height < minHeight) {
        return false
    }
    if windowOverlapsAnyScreen(rect, screens: screens) {
        return false
    }
    if isWindowVisiblyOnAnyScreen(onScreenBounds: onScreenBounds, screens: screens) {
        return false
    }
    return true
}

enum QuietCheckVerdict: String {
    case passed = "过"
    case failed = "没过"
    case untested = "没测"
}

func makeQuietCheckEntry(
    verdict: QuietCheckVerdict,
    reason: String,
    extra: [String: Any] = [:]
) -> [String: Any] {
    var entry = extra
    switch verdict {
    case .passed:
        entry["ok"] = true
    case .failed:
        entry["ok"] = false
    case .untested:
        entry["ok"] = NSNull()
        if entry["status"] == nil {
            entry["status"] = "untested"
        }
    }
    entry["result"] = verdict.rawValue
    entry["reason"] = reason
    if entry["detail"] == nil {
        entry["detail"] = reason
    }
    return entry
}

/// Runs independent quiet checks in order: a failed or untested check NEVER aborts subsequent checks.
/// Only a safety-fatal condition (`shouldStop() == true`) skips remaining checks and records them as "没测".
func runQuietCheckSequence(
    _ steps: [(name: String, run: () -> [String: Any])],
    shouldStop: () -> Bool,
    stopReason: () -> String
) -> [String: Any] {
    var out: [String: Any] = [:]
    for step in steps {
        if shouldStop() {
            out[step.name] = makeQuietCheckEntry(verdict: .untested, reason: stopReason())
            continue
        }
        out[step.name] = step.run()
    }
    return out
}

func makeWindowStep(
    stage: String,
    label: String,
    pid: pid_t,
    screens: [CGRect],
    fallbackFrame: CGRect? = nil
) -> [String: Any] {
    let axRect = windowFrame(for: pid)
    let cgWin = primaryCGWindow(for: pid, appHidden: true)
    let rect = axRect ?? cgWin?.bounds ?? fallbackFrame
    let onScreenBounds = onScreenWindowBounds(for: pid)
    let overlapsScreen = rect.map { windowOverlapsAnyScreen($0, screens: screens) } ?? false
    let visibleOnScreen = isWindowVisiblyOnAnyScreen(onScreenBounds: onScreenBounds, screens: screens)
    let source: String
    if axRect != nil {
        source = "ax"
    } else if cgWin != nil {
        source = "cg_window_list"
    } else if fallbackFrame != nil {
        source = "fallback"
    } else {
        source = "none"
    }
    return [
        "stage": stage,
        "label": label,
        "width": rect.map { round(Double($0.width) * 10.0) / 10.0 } ?? NSNull(),
        "height": rect.map { round(Double($0.height) * 10.0) / 10.0 } ?? NSNull(),
        "x": rect.map { round(Double($0.origin.x) * 10.0) / 10.0 } ?? NSNull(),
        "y": rect.map { round(Double($0.origin.y) * 10.0) / 10.0 } ?? NSNull(),
        "onScreen": visibleOnScreen,
        "overlapsScreen": overlapsScreen,
        "source": source,
    ]
}

func axErrorName(_ err: AXError) -> String {
    switch err {
    case .success: return "success"
    case .failure: return "failure"
    case .illegalArgument: return "illegalArgument"
    case .invalidUIElement: return "invalidUIElement"
    case .invalidUIElementObserver: return "invalidUIElementObserver"
    case .cannotComplete: return "cannotComplete"
    case .attributeUnsupported: return "attributeUnsupported"
    case .actionUnsupported: return "actionUnsupported"
    case .notificationUnsupported: return "notificationUnsupported"
    case .notImplemented: return "notImplemented"
    case .notificationAlreadyRegistered: return "notificationAlreadyRegistered"
    case .notificationNotRegistered: return "notificationNotRegistered"
    case .apiDisabled: return "apiDisabled"
    case .noValue: return "noValue"
    case .parameterizedAttributeUnsupported: return "parameterizedAttributeUnsupported"
    case .notEnoughPrecision: return "notEnoughPrecision"
    @unknown default: return "code_\(err.rawValue)"
    }
}

func collectWindowLookup(pid: pid_t, logDir: URL, portableDir: URL? = nil) -> [String: Any] {
    let appEl = AXUIElementCreateApplication(pid)
    var windowsRef: CFTypeRef?
    let windowsErr = AXUIElementCopyAttributeValue(appEl, kAXWindowsAttribute as CFString, &windowsRef)
    var axWindowCount = 0
    var axWindowSizes: [[String: Any]] = []
    if windowsErr == .success, let axWindows = windowsRef as? [AXUIElement] {
        axWindowCount = axWindows.count
        for win in axWindows {
            var sizeRef: CFTypeRef?
            let sizeErr = AXUIElementCopyAttributeValue(win, kAXSizeAttribute as CFString, &sizeRef)
            if sizeErr == .success, let sVal = sizeRef {
                var size = CGSize.zero
                if AXValueGetValue(sVal as! AXValue, .cgSize, &size) {
                    axWindowSizes.append([
                        "width": Double(size.width),
                        "height": Double(size.height),
                    ])
                    continue
                }
            }
            axWindowSizes.append([
                "width": NSNull(),
                "height": NSNull(),
                "sizeError": Int(sizeErr.rawValue),
            ])
        }
    }
    var hiddenRef: CFTypeRef?
    let hiddenErr = AXUIElementCopyAttributeValue(appEl, kAXHiddenAttribute as CFString, &hiddenRef)
    var roleRef: CFTypeRef?
    let roleErr = AXUIElementCopyAttributeValue(appEl, kAXRoleAttribute as CFString, &roleRef)

    let axInfo: [String: Any] = [
        "windowsError": Int(windowsErr.rawValue),
        "windowsErrorName": axErrorName(windowsErr),
        "windowCount": axWindowCount,
        "windowSizes": axWindowSizes,
        "hiddenError": Int(hiddenErr.rawValue),
        "hiddenErrorName": axErrorName(hiddenErr),
        "hiddenValue": (hiddenErr == .success ? (hiddenRef as? Bool).map { $0 as Any } : nil) ?? NSNull(),
        "roleError": Int(roleErr.rawValue),
        "roleErrorName": axErrorName(roleErr),
        "roleValue": (roleErr == .success ? (roleRef as? String).map { $0 as Any } : nil) ?? NSNull(),
    ]

    let cgAll = allCGWindows()
    let cgReadable = (cgAll != nil)
    var cgWindows: [[String: Any]] = []
    if let list = cgAll {
        for win in list where win.ownerPID == pid {
            cgWindows.append([
                "windowId": Int(win.windowID),
                "x": Double(win.bounds.origin.x),
                "y": Double(win.bounds.origin.y),
                "width": Double(win.bounds.width),
                "height": Double(win.bounds.height),
                "layer": win.layer,
                "isOnscreen": win.isOnscreen,
                "alpha": win.alpha,
            ])
        }
    }

    let appHidden: Any = onMain {
        NSRunningApplication(processIdentifier: pid)?.isHidden
    }.map { $0 as Any } ?? NSNull()

    let logTail = readLogTailLines(logDir: logDir, portableDir: portableDir, count: 3)

    return [
        "ax": axInfo,
        "cgWindowsReadable": cgReadable,
        "cgWindows": cgWindows,
        "appHidden": appHidden,
        "logTail": logTail,
    ]
}

func isPortableDirPresent(appPath: String) -> Bool {
    let portableURL = URL(fileURLWithPath: appPath).appendingPathComponent("Contents/MacOS/portable")
    let fm = FileManager.default
    var isDir: ObjCBool = false
    guard let attrs = try? fm.attributesOfItem(atPath: portableURL.path),
          attrs[.type] as? FileAttributeType != .typeSymbolicLink else {
        return false
    }
    return fm.fileExists(atPath: portableURL.path, isDirectory: &isDir) && isDir.boolValue
}

func isSystemApplicationBundle(_ appPath: String) -> Bool {
    let resolved = URL(fileURLWithPath: appPath).standardizedFileURL.resolvingSymlinksInPath().path
    let homeApps = URL(fileURLWithPath: NSHomeDirectory())
        .appendingPathComponent("Applications")
        .standardizedFileURL
        .resolvingSymlinksInPath()
        .path
    for prefix in ["/Applications/", "/System/", "\(homeApps)/"] {
        if resolved.hasPrefix(prefix) || resolved == String(prefix.dropLast()) {
            return true
        }
    }
    return false
}

/// Removes `<app>/Contents/MacOS/portable/startup/running` ONLY for our built bundle's real portable dir
/// when no process of this bundle is running. Never touches `/Applications` or symlink targets.
@discardableResult
func clearStaleStartupMarker(appPath: String, hasRunningAppProcess: Bool) -> Bool {
    guard !hasRunningAppProcess else { return false }
    guard !isSystemApplicationBundle(appPath) else { return false }
    guard isPortableDirPresent(appPath: appPath) else { return false }
    let fm = FileManager.default
    let portableURL = URL(fileURLWithPath: appPath).appendingPathComponent("Contents/MacOS/portable")
    let startupURL = portableURL.appendingPathComponent("startup")
    let runningURL = startupURL.appendingPathComponent("running")
    guard let startupAttrs = try? fm.attributesOfItem(atPath: startupURL.path),
          startupAttrs[.type] as? FileAttributeType == .typeDirectory else {
        return false
    }
    guard let runningAttrs = try? fm.attributesOfItem(atPath: runningURL.path),
          runningAttrs[.type] as? FileAttributeType == .typeRegular else {
        return false
    }
    do {
        try fm.removeItem(at: runningURL)
        return true
    } catch {
        return false
    }
}

func ownedProcessExited(_ pid: pid_t) -> Bool {
    guard pid > 0 else { return true }
    if !processIsAlive(pid) { return true }
    if let app = NSRunningApplication(processIdentifier: pid), app.isTerminated {
        return true
    }
    return false
}

func runSelfTest() -> (Int32, [String: Any]) {
    let appPath = "/Applications/Concat.app"
    let concatBin = "/Applications/Concat.app/Contents/MacOS/concat"
    let safariBin = "/Applications/Safari.app/Contents/MacOS/Safari"
    let editorBin = "/Applications/TextEdit.app/Contents/MacOS/TextEdit"

    let scenarios: [(name: String, before: FrontmostSnapshot, after: FrontmostSnapshot, beforeProcs: [pid_t: String], currProcs: [pid_t: String], expected: FocusVerdict)] = [
        (
            "stolen_workspace_only",
            FrontmostSnapshot(workspacePID: 100, topWindowPID: 100),
            FrontmostSnapshot(workspacePID: 200, topWindowPID: 100),
            [100: editorBin],
            [100: editorBin, 200: concatBin],
            .stolen
        ),
        (
            "stolen_top_window_only",
            FrontmostSnapshot(workspacePID: 100, topWindowPID: 100),
            FrontmostSnapshot(workspacePID: 100, topWindowPID: 200),
            [100: editorBin],
            [100: editorBin, 200: concatBin],
            .stolen
        ),
        (
            "no_change",
            FrontmostSnapshot(workspacePID: 100, topWindowPID: 100),
            FrontmostSnapshot(workspacePID: 100, topWindowPID: 100),
            [100: editorBin],
            [100: editorBin],
            .notStolen
        ),
        (
            "user_switched_other_app",
            FrontmostSnapshot(workspacePID: 100, topWindowPID: 100),
            FrontmostSnapshot(workspacePID: 300, topWindowPID: 300),
            [100: editorBin, 300: safariBin],
            [100: editorBin, 300: safariBin],
            .notStolen
        ),
        (
            "preexisting_same_app",
            FrontmostSnapshot(workspacePID: 100, topWindowPID: 100),
            FrontmostSnapshot(workspacePID: 400, topWindowPID: 400),
            [100: editorBin, 400: concatBin],
            [100: editorBin, 400: concatBin],
            .notStolen
        ),
        (
            "signal_unreadable_blind",
            FrontmostSnapshot(workspacePID: 100, topWindowPID: 100),
            FrontmostSnapshot(workspacePID: 100, topWindowPID: nil),
            [100: editorBin],
            [100: editorBin],
            .blind
        ),
    ]

    var results: [[String: Any]] = []
    var allPassed = true
    for item in scenarios {
        let actual = judgeFocusChange(
            before: item.before,
            after: item.after,
            beforeProcesses: item.beforeProcs,
            currentProcesses: item.currProcs,
            appPath: appPath
        )
        let ok = actual == item.expected
        if !ok { allPassed = false }
        results.append([
            "name": item.name,
            "expected": item.expected.rawValue,
            "actual": actual.rawValue,
            "ok": ok,
        ])
    }

    // Selftest case: process table line containing invalid UTF-8 byte (0x8F) must still parse PID and path.
    var badSample = Data()
    badSample.append(Data("101 /Applications/TextEdit.app/Contents/MacOS/TextEdit\n".utf8))
    badSample.append(Data("202 /Applications/Bad".utf8))
    badSample.append(0x8F)
    badSample.append(Data("Dir/helper --flag\n".utf8))
    badSample.append(Data("303 /Applications/Concat.app/Contents/MacOS/concat --project /tmp/p\n".utf8))
    let parsedRows = parseProcessTable(badSample)
    let badRow = parsedRows.first(where: { $0.pid == 202 })
    let concatRow = parsedRows.first(where: { $0.pid == 303 })
    let badRowOk = parsedRows.count == 3
        && (badRow?.args.contains("/Applications/Bad") == true)
        && (badRow?.args.contains("Dir/helper") == true)
        && (concatRow?.args.contains("/Applications/Concat.app/Contents/MacOS/concat") == true)
    if !badRowOk { allPassed = false }
    results.append([
        "name": "process_table_invalid_utf8_row",
        "expected": "parsed_all_3_rows_with_bad_byte_path",
        "actual": badRowOk ? "parsed_all_3_rows_with_bad_byte_path" : "count=\(parsedRows.count)",
        "ok": badRowOk,
    ])

    // Selftest case: live process table read must succeed and contain this probe's own PID.
    let selfPID = getpid()
    let liveRows = readProcessList()
    let liveCount = liveRows?.count ?? 0
    let liveContainsSelf = liveRows?.contains(where: { $0.pid == selfPID }) == true
    if !liveContainsSelf { allPassed = false }
    results.append([
        "name": "process_table_live_contains_self",
        "expected": "contains_self_pid",
        "actual": liveContainsSelf ? "contains_self_pid" : "unreadable_or_missing_self",
        "selfPid": Int(selfPID),
        "processCount": liveCount,
        "ok": liveContainsSelf,
    ])

    // Selftest cases: pure user idle judgment at 0s, 59s, 60s, and unreadable inputs.
    let idleScenarios: [(name: String, samples: [Double?], expectedIdle: Bool, expectSeconds: Double?, expectDetailToken: String)] = [
        ("user_idle_0s", [0.0, 120.0], false, 0.0, "0 秒前"),
        ("user_idle_59s", [59.0, 90.0], false, 59.0, "59 秒前"),
        ("user_idle_60s", [60.0, 120.0], true, 60.0, "60 秒"),
        ("user_idle_unreadable_nil", [nil, 120.0], false, nil, "读不到"),
        ("user_idle_unreadable_empty", [], false, nil, "读不到"),
        ("user_idle_unreadable_nan", [Double.nan], false, nil, "读不到"),
    ]
    for item in idleScenarios {
        let verdict = judgeUserIdle(item.samples)
        let ok = verdict.isIdle == item.expectedIdle
            && verdict.secondsSinceLastInput == item.expectSeconds
            && verdict.detail.contains(item.expectDetailToken)
        if !ok { allPassed = false }
        results.append([
            "name": item.name,
            "expectedIdle": item.expectedIdle,
            "actualIdle": verdict.isIdle,
            "detail": verdict.detail,
            "ok": ok,
        ])
    }

    // Selftest case: FATAL line extraction picks the last FATAL line.
    let sampleLog = "INFO startup\nFATAL [main] first\nFATAL [main] crash: SIGSEGV at 0x0\n"
    let extracted = extractFatalLine(from: sampleLog)
    let fatalOk = extracted == "FATAL [main] crash: SIGSEGV at 0x0" && extractFatalLine(from: "INFO ok\n") == nil
    if !fatalOk { allPassed = false }
    results.append([
        "name": "fatal_line_extract",
        "expected": "FATAL [main] crash: SIGSEGV at 0x0",
        "actual": extracted ?? "nil",
        "ok": fatalOk,
    ])

    // Selftest cases: pure CGWindowList primary window selection.
    let targetPID: pid_t = 500
    let otherPID: pid_t = 600
    let cgEmpty = selectPrimaryCGWindow(from: [], pid: targetPID)
    let cgEmptyOk = (cgEmpty == nil)
    if !cgEmptyOk { allPassed = false }
    results.append([
        "name": "cg_window_select_empty",
        "expected": "nil",
        "actual": cgEmpty == nil ? "nil" : "\(cgEmpty!.windowID)",
        "ok": cgEmptyOk,
    ])

    let cgSmallList: [CGWindowCandidate] = [
        CGWindowCandidate(windowID: 10, ownerPID: targetPID, layer: 0, bounds: CGRect(x: 0, y: 0, width: 1440, height: 24), isOnscreen: true, alpha: 1.0),
        CGWindowCandidate(windowID: 11, ownerPID: targetPID, layer: 0, bounds: CGRect(x: 0, y: 0, width: 200, height: 150), isOnscreen: true, alpha: 1.0),
        CGWindowCandidate(windowID: 12, ownerPID: targetPID, layer: 25, bounds: CGRect(x: 0, y: 0, width: 1280, height: 720), isOnscreen: true, alpha: 1.0),
    ]
    let cgSmall = selectPrimaryCGWindow(from: cgSmallList, pid: targetPID)
    let cgSmallOk = (cgSmall == nil)
    if !cgSmallOk { allPassed = false }
    results.append([
        "name": "cg_window_select_small_only",
        "expected": "nil",
        "actual": cgSmall == nil ? "nil" : "\(cgSmall!.windowID)",
        "ok": cgSmallOk,
    ])

    let cgTwoLargeList: [CGWindowCandidate] = [
        CGWindowCandidate(windowID: 21, ownerPID: targetPID, layer: 0, bounds: CGRect(x: 10, y: 10, width: 800, height: 600), isOnscreen: false, alpha: 1.0),
        CGWindowCandidate(windowID: 22, ownerPID: targetPID, layer: 0, bounds: CGRect(x: 20, y: 20, width: 1280, height: 720), isOnscreen: false, alpha: 1.0),
    ]
    let cgLargest = selectPrimaryCGWindow(from: cgTwoLargeList, pid: targetPID)
    let cgLargestOk = (cgLargest?.windowID == 22)
    if !cgLargestOk { allPassed = false }
    results.append([
        "name": "cg_window_select_largest_area",
        "expected": "22",
        "actual": cgLargest.map { "\($0.windowID)" } ?? "nil",
        "ok": cgLargestOk,
    ])

    let cgOtherOnlyList: [CGWindowCandidate] = [
        CGWindowCandidate(windowID: 31, ownerPID: otherPID, layer: 0, bounds: CGRect(x: 0, y: 0, width: 2560, height: 1440), isOnscreen: true, alpha: 1.0),
    ]
    let cgOtherMixedList: [CGWindowCandidate] = [
        CGWindowCandidate(windowID: 31, ownerPID: otherPID, layer: 0, bounds: CGRect(x: 0, y: 0, width: 2560, height: 1440), isOnscreen: true, alpha: 1.0),
        CGWindowCandidate(windowID: 32, ownerPID: targetPID, layer: 0, bounds: CGRect(x: 0, y: 0, width: 640, height: 480), isOnscreen: false, alpha: 1.0),
    ]
    let cgOtherOnly = selectPrimaryCGWindow(from: cgOtherOnlyList, pid: targetPID)
    let cgOtherMixed = selectPrimaryCGWindow(from: cgOtherMixedList, pid: targetPID)
    let cgOtherOk = (cgOtherOnly == nil && cgOtherMixed?.windowID == 32)
    if !cgOtherOk { allPassed = false }
    results.append([
        "name": "cg_window_select_ignores_other_pid",
        "expected": "nil_and_32",
        "actual": "\(cgOtherOnly.map { "\($0.windowID)" } ?? "nil")_and_\(cgOtherMixed.map { "\($0.windowID)" } ?? "nil")",
        "ok": cgOtherOk,
    ])

    // Selftest cases: hidden app accepts 260x333 layer-0 window; visible app rejects 260x333 and keeps waiting.
    let cgSingle260x333: [CGWindowCandidate] = [
        CGWindowCandidate(windowID: 41, ownerPID: targetPID, layer: 0, bounds: CGRect(x: 830, y: 257, width: 260, height: 333), isOnscreen: false, alpha: 1.0),
    ]
    let cgHiddenSmall = selectPrimaryCGWindow(from: cgSingle260x333, pid: targetPID, appHidden: true)
    let cgHiddenSmallOk = (cgHiddenSmall?.windowID == 41)
    if !cgHiddenSmallOk { allPassed = false }
    results.append([
        "name": "cg_window_select_hidden_small_accepted",
        "expected": "41",
        "actual": cgHiddenSmall.map { "\($0.windowID)" } ?? "nil",
        "ok": cgHiddenSmallOk,
    ])

    let cgVisibleSmall = selectPrimaryCGWindow(from: cgSingle260x333, pid: targetPID, appHidden: false)
    let cgVisibleSmallOk = (cgVisibleSmall == nil)
    if !cgVisibleSmallOk { allPassed = false }
    results.append([
        "name": "cg_window_select_visible_small_rejected",
        "expected": "nil",
        "actual": cgVisibleSmall.map { "\($0.windowID)" } ?? "nil",
        "ok": cgVisibleSmallOk,
    ])

    let cgHiddenMulti: [CGWindowCandidate] = [
        CGWindowCandidate(windowID: 42, ownerPID: targetPID, layer: 0, bounds: CGRect(x: 0, y: 0, width: 100, height: 80), isOnscreen: false, alpha: 1.0),
        CGWindowCandidate(windowID: 43, ownerPID: targetPID, layer: 0, bounds: CGRect(x: 830, y: 257, width: 260, height: 333), isOnscreen: false, alpha: 1.0),
        CGWindowCandidate(windowID: 44, ownerPID: targetPID, layer: 25, bounds: CGRect(x: 0, y: 0, width: 1280, height: 720), isOnscreen: false, alpha: 1.0),
    ]
    let cgHiddenLargest = selectPrimaryCGWindow(from: cgHiddenMulti, pid: targetPID, appHidden: true)
    let cgHiddenLargestOk = (cgHiddenLargest?.windowID == 43)
    if !cgHiddenLargestOk { allPassed = false }
    results.append([
        "name": "cg_window_select_hidden_picks_largest_layer0",
        "expected": "43",
        "actual": cgHiddenLargest.map { "\($0.windowID)" } ?? "nil",
        "ok": cgHiddenLargestOk,
    ])

    // Selftest cases: offscreen confirmation gate before and after unhide.
    let sampleScreens = [CGRect(x: 0, y: 0, width: 1920, height: 1080)]
    let offHiddenSmallOk = isFrameConfirmedOffscreen(
        CGRect(x: 3920, y: 80, width: 260, height: 333),
        onScreenBounds: [],
        screens: sampleScreens,
        requireMinSize: false
    )
    let onScreenBlocksUnhide = !isFrameConfirmedOffscreen(
        CGRect(x: 830, y: 257, width: 260, height: 333),
        onScreenBounds: [],
        screens: sampleScreens,
        requireMinSize: false
    )
    let nilBlocksUnhide = !isFrameConfirmedOffscreen(
        nil,
        onScreenBounds: [],
        screens: sampleScreens,
        requireMinSize: false
    )
    let afterUnhideSmallRejected = !isFrameConfirmedOffscreen(
        CGRect(x: 3920, y: 80, width: 260, height: 333),
        onScreenBounds: [],
        screens: sampleScreens,
        requireMinSize: true
    )
    let afterUnhideExpandedOk = isFrameConfirmedOffscreen(
        CGRect(x: 3920, y: 80, width: 1280, height: 720),
        onScreenBounds: [],
        screens: sampleScreens,
        requireMinSize: true
    )
    let offscreenGateOk = offHiddenSmallOk && onScreenBlocksUnhide && nilBlocksUnhide && afterUnhideSmallRejected && afterUnhideExpandedOk
    if !offscreenGateOk { allPassed = false }
    results.append([
        "name": "offscreen_gate_before_and_after_unhide",
        "expected": "all_5_assertions_pass",
        "actual": offscreenGateOk ? "all_5_assertions_pass" : "failed",
        "ok": offscreenGateOk,
    ])

    // Selftest Rule 1 (negative): AX coords inside screen with empty onScreenBounds does NOT count as visible and does NOT abort.
    let clampedRect = CGRect(x: 1660, y: 80, width: 260, height: 333)
    let offExpandedRect = CGRect(x: 3920, y: 80, width: 1280, height: 720)
    let axOnlyNotVisible = !isWindowVisiblyOnAnyScreen(onScreenBounds: [], screens: sampleScreens)
    var axOnlyTracker = PostUnhideTracker(screens: sampleScreens)
    let axOnlyAction = axOnlyTracker.step(axFrame: clampedRect, onScreenBounds: [], dtMs: 60.0)
    let axOnlyOk = axOnlyNotVisible && axOnlyAction == .moveOffscreen && axOnlyTracker.onScreenMs == 0.0
    if !axOnlyOk { allPassed = false }
    results.append([
        "name": "on_screen_ax_coords_only_not_visible",
        "expected": "not_visible_and_move_offscreen",
        "actual": axOnlyOk ? "not_visible_and_move_offscreen" : "action=\(axOnlyAction.rawValue),ms=\(axOnlyTracker.onScreenMs)",
        "ok": axOnlyOk,
    ])

    // Selftest Rule 1 (positive): non-empty onScreenBounds overlapping a screen IS visible on screen.
    let cgBoundsVisible = isWindowVisiblyOnAnyScreen(onScreenBounds: [clampedRect], screens: sampleScreens)
    let cgBoundsOffscreenIgnored = !isWindowVisiblyOnAnyScreen(onScreenBounds: [offExpandedRect], screens: sampleScreens)
    let rule1PosOk = cgBoundsVisible && cgBoundsOffscreenIgnored
    if !rule1PosOk { allPassed = false }
    results.append([
        "name": "on_screen_cg_bounds_detected",
        "expected": "visible_true_and_offscreen_false",
        "actual": rule1PosOk ? "visible_true_and_offscreen_false" : "visible=\(cgBoundsVisible),offIgnored=\(cgBoundsOffscreenIgnored)",
        "ok": rule1PosOk,
    ])

    // Selftest Rule 2 (positive): after unhide, immediate move then 3 consecutive confirmed offscreen >=300x200 ticks -> ready.
    var rule2Pos = PostUnhideTracker(screens: sampleScreens)
    let r2Step0 = rule2Pos.step(axFrame: clampedRect, onScreenBounds: [], dtMs: 60.0)
    let r2Step1 = rule2Pos.step(axFrame: offExpandedRect, onScreenBounds: [], dtMs: 60.0)
    let r2Step2 = rule2Pos.step(axFrame: offExpandedRect, onScreenBounds: [], dtMs: 60.0)
    let r2Step3 = rule2Pos.step(axFrame: offExpandedRect, onScreenBounds: [], dtMs: 60.0)
    let rule2PosOk = (r2Step0 == .moveOffscreen)
        && (r2Step1 == .keepWaiting)
        && (r2Step2 == .keepWaiting)
        && (r2Step3 == .ready)
        && (rule2Pos.consecutiveReady == 3)
        && (rule2Pos.onScreenMs == 0.0)
    if !rule2PosOk { allPassed = false }
    results.append([
        "name": "post_unhide_move_3_consecutive_ready",
        "expected": "move_then_3_consecutive_ready",
        "actual": rule2PosOk ? "move_then_3_consecutive_ready" : "\(r2Step0.rawValue),\(r2Step1.rawValue),\(r2Step2.rawValue),\(r2Step3.rawValue)",
        "ok": rule2PosOk,
    ])

    // Selftest Rule 2 (negative): 2 ready ticks + 1 slip resets streak; nil AX vs small AX distinguished.
    var rule2Neg = PostUnhideTracker(screens: sampleScreens)
    _ = rule2Neg.step(axFrame: offExpandedRect, onScreenBounds: [], dtMs: 60.0)
    _ = rule2Neg.step(axFrame: offExpandedRect, onScreenBounds: [], dtMs: 60.0)
    let slipAction = rule2Neg.step(axFrame: CGRect(x: 3920, y: 80, width: 260, height: 333), onScreenBounds: [], dtMs: 60.0)
    let slipResetOk = (slipAction == .moveOffscreen) && (rule2Neg.consecutiveReady == 0)
    var nilTracker = PostUnhideTracker(screens: sampleScreens)
    let nilAction = nilTracker.step(axFrame: nil, onScreenBounds: [], dtMs: 60.0)
    var smallTracker = PostUnhideTracker(screens: sampleScreens)
    let smallAction = smallTracker.step(axFrame: CGRect(x: 3920, y: 80, width: 260, height: 333), onScreenBounds: [], dtMs: 60.0)
    let rule2NegOk = slipResetOk
        && (nilAction == .keepWaiting && !nilTracker.everSawAXWindow)
        && (smallAction == .moveOffscreen && smallTracker.everSawAXWindow && !smallTracker.everReachedMinSize)
    if !rule2NegOk { allPassed = false }
    results.append([
        "name": "post_unhide_move_resets_and_distinguishes_missing_vs_small",
        "expected": "slip_resets_and_nil_vs_small_distinct",
        "actual": rule2NegOk ? "slip_resets_and_nil_vs_small_distinct" : "failed",
        "ok": rule2NegOk,
    ])

    // Selftest Rule 3 (positive / continues): visible on screen for 0.3s (300ms) then moved offscreen -> continues and becomes ready.
    var visibleShort = PostUnhideTracker(screens: sampleScreens)
    var shortAborted = false
    for _ in 0..<5 {
        let act = visibleShort.step(axFrame: clampedRect, onScreenBounds: [clampedRect], dtMs: 60.0)
        if act == .abortOnScreen { shortAborted = true }
    }
    let shortAfter1 = visibleShort.step(axFrame: offExpandedRect, onScreenBounds: [], dtMs: 60.0)
    let shortAfter2 = visibleShort.step(axFrame: offExpandedRect, onScreenBounds: [], dtMs: 60.0)
    let shortAfter3 = visibleShort.step(axFrame: offExpandedRect, onScreenBounds: [], dtMs: 60.0)
    let visibleShortOk = !shortAborted
        && abs(visibleShort.onScreenMs - 300.0) < 0.01
        && shortAfter1 == .keepWaiting
        && shortAfter2 == .keepWaiting
        && shortAfter3 == .ready
    if !visibleShortOk { allPassed = false }
    results.append([
        "name": "post_unhide_visible_0_3s_then_moved_continues",
        "expected": "ready_with_300ms",
        "actual": visibleShortOk ? "ready_with_300ms" : "aborted=\(shortAborted),ms=\(visibleShort.onScreenMs),last=\(shortAfter3.rawValue)",
        "ok": visibleShortOk,
    ])

    // Selftest Rule 3 (negative / stops): visible on screen for 1.2s without moving away -> aborts.
    var visibleLong = PostUnhideTracker(screens: sampleScreens)
    var longAbortAction: PostUnhideStepAction = .keepWaiting
    var abortAtMs: Double = 0.0
    for _ in 0..<20 {
        let act = visibleLong.step(axFrame: clampedRect, onScreenBounds: [clampedRect], dtMs: 60.0)
        if act == .abortOnScreen {
            longAbortAction = act
            abortAtMs = visibleLong.onScreenMs
            break
        }
    }
    var visibleLongSingle = PostUnhideTracker(screens: sampleScreens)
    let singleLongAct = visibleLongSingle.step(axFrame: clampedRect, onScreenBounds: [clampedRect], dtMs: 1200.0)
    let visibleLongOk = (longAbortAction == .abortOnScreen)
        && (abortAtMs > 1000.0 && abortAtMs <= 1200.0)
        && (singleLongAct == .abortOnScreen)
        && abs(visibleLongSingle.onScreenMs - 1200.0) < 0.01
    if !visibleLongOk { allPassed = false }
    results.append([
        "name": "post_unhide_visible_1_2s_aborts",
        "expected": "abort_over_1000ms",
        "actual": visibleLongOk ? "abort_over_1000ms" : "act=\(longAbortAction.rawValue),atMs=\(abortAtMs),single=\(singleLongAct.rawValue)",
        "ok": visibleLongOk,
    ])

    // Selftest Rule 5: startup/running marker cleared only for our non-system real portable dir when no process runs.
    let markerRoot = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("concat-probe-selftest-\(UUID().uuidString)")
    let fakeBundle = markerRoot.appendingPathComponent("Concat.app")
    let fakeStartup = fakeBundle.appendingPathComponent("Contents/MacOS/portable/startup")
    let fakeRunning = fakeStartup.appendingPathComponent("running")
    let fmTest = FileManager.default
    var markerTestOk = false
    if (try? fmTest.createDirectory(at: fakeStartup, withIntermediateDirectories: true)) != nil {
        _ = fmTest.createFile(atPath: fakeRunning.path, contents: Data("1".utf8))
        let blockedWhenRunning = !clearStaleStartupMarker(appPath: fakeBundle.path, hasRunningAppProcess: true)
            && fmTest.fileExists(atPath: fakeRunning.path)
        let clearedWhenIdle = clearStaleStartupMarker(appPath: fakeBundle.path, hasRunningAppProcess: false)
            && !fmTest.fileExists(atPath: fakeRunning.path)
        let systemRejected = isSystemApplicationBundle("/Applications/Concat.app")
            && !clearStaleStartupMarker(appPath: "/Applications/Concat.app", hasRunningAppProcess: false)
        markerTestOk = blockedWhenRunning && clearedWhenIdle && systemRejected
        try? fmTest.removeItem(at: markerRoot)
    }
    if !markerTestOk { allPassed = false }
    results.append([
        "name": "startup_marker_cleanup_rules",
        "expected": "running_blocks_idle_clears_system_rejected",
        "actual": markerTestOk ? "running_blocks_idle_clears_system_rejected" : "failed",
        "ok": markerTestOk,
    ])

    // Selftest case: check sequence continues after a failure or untested item.
    var visitedSeq: [String] = []
    let seqResults = runQuietCheckSequence(
        [
            ("quietWebClick", {
                visitedSeq.append("quietWebClick")
                return makeQuietCheckEntry(verdict: .failed, reason: "左边网页没点中")
            }),
            ("quietEditorClick", {
                visitedSeq.append("quietEditorClick")
                return makeQuietCheckEntry(verdict: .passed, reason: "点剪辑区后画面有变化")
            }),
            ("quietResize", {
                visitedSeq.append("quietResize")
                return makeQuietCheckEntry(verdict: .untested, reason: "截图为空，没测")
            }),
            ("quietFocusLoss", {
                visitedSeq.append("quietFocusLoss")
                return makeQuietCheckEntry(verdict: .passed, reason: "失去焦点后正常")
            }),
        ],
        shouldStop: { false },
        stopReason: { "stopped" }
    )
    let seqOk = visitedSeq == ["quietWebClick", "quietEditorClick", "quietResize", "quietFocusLoss"]
        && (seqResults["quietWebClick"] as? [String: Any])?["result"] as? String == "没过"
        && (seqResults["quietEditorClick"] as? [String: Any])?["result"] as? String == "过"
        && (seqResults["quietResize"] as? [String: Any])?["result"] as? String == "没测"
        && (seqResults["quietFocusLoss"] as? [String: Any])?["result"] as? String == "过"
    if !seqOk { allPassed = false }
    results.append([
        "name": "quiet_check_sequence_continues_after_failure",
        "expected": "all_4_executed_with_verdicts",
        "actual": seqOk ? "all_4_executed_with_verdicts" : visitedSeq.joined(separator: ","),
        "ok": seqOk,
    ])

    // Selftest case: log tail sanitization strips local paths while keeping URLs and status text.
    let rawTailSample = "16:58:52 INFO log /Users/someone/.photo-content-os/Concat.app/logs/a.log\n16:58:53 INFO proxy /var/folders/w0/abc/T/src.mp4: written to ~/tmp/out.mp4\n16:58:54 INFO start http://127.0.0.1:8080/other · the window is up\n"
    let sanitizedTail = extractLogTailLines(from: rawTailSample, count: 3)
    let tailJoined = sanitizedTail.joined(separator: "\n")
    let tailOk = sanitizedTail.count == 3
        && !tailJoined.contains("/Users/")
        && !tailJoined.contains("/var/folders/")
        && !tailJoined.contains("~/tmp/")
        && tailJoined.contains("http://127.0.0.1:8080/other")
        && tailJoined.contains("the window is up")
    if !tailOk { allPassed = false }
    results.append([
        "name": "log_tail_strip_local_paths",
        "expected": "3_lines_without_local_paths",
        "actual": tailOk ? "3_lines_without_local_paths" : tailJoined,
        "ok": tailOk,
    ])

    // Selftest E02i (1): reopen dialog only (English curly apostrophe) -> press "Don’t Reopen".
    let reopenCurly = classifyAXWindows([
        AXWindowSnapshot(subrole: "AXDialog", width: 260, height: 333, buttonTitles: ["Reopen", "Don\u{2019}t Reopen"]),
    ])
    let reopenCurlyOk = (reopenCurly == .pressReopenCancel(windowIndex: 0, buttonIndex: 1))
    if !reopenCurlyOk { allPassed = false }
    results.append([
        "name": "window_classify_reopen_dialog_en_curly",
        "expected": "pressReopenCancel(0,1)",
        "actual": "\(reopenCurly)",
        "ok": reopenCurlyOk,
    ])

    // Selftest E02i (2): reopen dialog only (English straight apostrophe) -> press "Don't Reopen".
    let reopenStraight = classifyAXWindows([
        AXWindowSnapshot(subrole: "AXDialog", width: 260, height: 333, buttonTitles: ["Don't Reopen", "Reopen"]),
    ])
    let reopenStraightOk = (reopenStraight == .pressReopenCancel(windowIndex: 0, buttonIndex: 0))
    if !reopenStraightOk { allPassed = false }
    results.append([
        "name": "window_classify_reopen_dialog_en_straight",
        "expected": "pressReopenCancel(0,0)",
        "actual": "\(reopenStraight)",
        "ok": reopenStraightOk,
    ])

    // Selftest E02i (3): reopen dialog only (Chinese) -> press "不重新打开".
    let reopenZh = classifyAXWindows([
        AXWindowSnapshot(subrole: "AXDialog", width: 260, height: 333, buttonTitles: ["重新打开", "不重新打开"]),
    ])
    let reopenZhOk = (reopenZh == .pressReopenCancel(windowIndex: 0, buttonIndex: 1))
    if !reopenZhOk { allPassed = false }
    results.append([
        "name": "window_classify_reopen_dialog_zh",
        "expected": "pressReopenCancel(0,1)",
        "actual": "\(reopenZh)",
        "ok": reopenZhOk,
    ])

    // Selftest E02i (4): both reopen dialog and main window present -> press dialog first.
    let dialogAndMain = classifyAXWindows([
        AXWindowSnapshot(subrole: "AXStandardWindow", width: 1340, height: 844, buttonTitles: []),
        AXWindowSnapshot(subrole: "AXDialog", width: 260, height: 333, buttonTitles: ["Reopen", "Don\u{2019}t Reopen"]),
    ])
    let dialogAndMainOk = (dialogAndMain == .pressReopenCancel(windowIndex: 1, buttonIndex: 1))
    if !dialogAndMainOk { allPassed = false }
    results.append([
        "name": "window_classify_reopen_dialog_and_main_presses_dialog_first",
        "expected": "pressReopenCancel(1,1)",
        "actual": "\(dialogAndMain)",
        "ok": dialogAndMainOk,
    ])

    // Selftest E02i (5): dialog with mismatched button titles -> stop, do not press.
    let unknownTitles = classifyAXWindows([
        AXWindowSnapshot(subrole: "AXDialog", width: 320, height: 220, buttonTitles: ["Save", "Cancel"]),
    ])
    let unknownTitlesOk = (unknownTitles == .dialogBlocking(windowIndex: 0))
    if !unknownTitlesOk { allPassed = false }
    results.append([
        "name": "window_classify_unknown_dialog_titles_blocks",
        "expected": "dialogBlocking(0)",
        "actual": "\(unknownTitles)",
        "ok": unknownTitlesOk,
    ])

    // Selftest E02i (6): dialog with 3 buttons -> stop, do not press.
    let threeButtons = classifyAXWindows([
        AXWindowSnapshot(subrole: "AXDialog", width: 320, height: 220, buttonTitles: ["Reopen", "Don\u{2019}t Reopen", "Cancel"]),
    ])
    let threeButtonsOk = (threeButtons == .dialogBlocking(windowIndex: 0))
    if !threeButtonsOk { allPassed = false }
    results.append([
        "name": "window_classify_three_button_dialog_blocks",
        "expected": "dialogBlocking(0)",
        "actual": "\(threeButtons)",
        "ok": threeButtonsOk,
    ])

    // Selftest E02i (7): 260x333 without buttons -> keep waiting.
    let smallNoButtonsDialog = classifyAXWindows([
        AXWindowSnapshot(subrole: "AXDialog", width: 260, height: 333, buttonTitles: []),
    ])
    let smallNoButtonsStd = classifyAXWindows([
        AXWindowSnapshot(subrole: "AXStandardWindow", width: 260, height: 333, buttonTitles: []),
    ])
    let smallNoButtonsOk = (smallNoButtonsDialog == .keepWaiting) && (smallNoButtonsStd == .keepWaiting)
    if !smallNoButtonsOk { allPassed = false }
    results.append([
        "name": "window_classify_small_no_buttons_keeps_waiting",
        "expected": "keepWaiting",
        "actual": "dialog=\(smallNoButtonsDialog),std=\(smallNoButtonsStd)",
        "ok": smallNoButtonsOk,
    ])

    // Selftest E02i (8): 1340x844 AXStandardWindow -> selected as main window.
    let mainStd = classifyAXWindows([
        AXWindowSnapshot(subrole: "AXStandardWindow", width: 1340, height: 844, buttonTitles: []),
    ])
    let mainStdOk = (mainStd == .mainWindow(windowIndex: 0))
    if !mainStdOk { allPassed = false }
    results.append([
        "name": "window_classify_main_standard_window_1340x844",
        "expected": "mainWindow(0)",
        "actual": "\(mainStd)",
        "ok": mainStdOk,
    ])

    // Selftest E02i (9a): placement other_space (not in on-screen list, cached AX readable inside screen coords) -> 3 consecutive ready.
    let otherSpaceRect = CGRect(x: 1880, y: 80, width: 1340, height: 844)
    let otherSpaceClass = classifyWindowPlacement(onScreenBounds: [], windowFrame: otherSpaceRect, screens: sampleScreens)
    var otherSpaceTracker = PostUnhideTracker(screens: sampleScreens)
    let os1 = otherSpaceTracker.step(axFrame: otherSpaceRect, onScreenBounds: [], dtMs: 60.0)
    let os2 = otherSpaceTracker.step(axFrame: otherSpaceRect, onScreenBounds: [], dtMs: 60.0)
    let os3 = otherSpaceTracker.step(axFrame: otherSpaceRect, onScreenBounds: [], dtMs: 60.0)
    let otherSpaceOk = (otherSpaceClass == .otherSpace)
        && os1 == .keepWaiting
        && os2 == .keepWaiting
        && os3 == .ready
        && otherSpaceTracker.confirmedPlacement == .otherSpace
        && otherSpaceTracker.onScreenMs == 0.0
    if !otherSpaceOk { allPassed = false }
    results.append([
        "name": "placement_classify_other_space",
        "expected": "other_space_ready_in_3",
        "actual": otherSpaceOk ? "other_space_ready_in_3" : "cls=\(String(describing: otherSpaceClass)),steps=\(os1),\(os2),\(os3),confirmed=\(String(describing: otherSpaceTracker.confirmedPlacement))",
        "ok": otherSpaceOk,
    ])

    // Selftest E02i (9b): placement offscreen (not touching any screen) -> 3 consecutive ready.
    let offscreenClass = classifyWindowPlacement(onScreenBounds: [], windowFrame: offExpandedRect, screens: sampleScreens)
    var offscreenTracker = PostUnhideTracker(screens: sampleScreens)
    let off1 = offscreenTracker.step(axFrame: offExpandedRect, onScreenBounds: [], dtMs: 60.0)
    let off2 = offscreenTracker.step(axFrame: offExpandedRect, onScreenBounds: [], dtMs: 60.0)
    let off3 = offscreenTracker.step(axFrame: offExpandedRect, onScreenBounds: [], dtMs: 60.0)
    let offscreenPlaceOk = (offscreenClass == .offscreen)
        && off1 == .keepWaiting
        && off2 == .keepWaiting
        && off3 == .ready
        && offscreenTracker.confirmedPlacement == .offscreen
    if !offscreenPlaceOk { allPassed = false }
    results.append([
        "name": "placement_classify_offscreen",
        "expected": "offscreen_ready_in_3",
        "actual": offscreenPlaceOk ? "offscreen_ready_in_3" : "cls=\(String(describing: offscreenClass)),confirmed=\(String(describing: offscreenTracker.confirmedPlacement))",
        "ok": offscreenPlaceOk,
    ])

    // Selftest E02i (9c): placement visible (present in on-screen list overlapping a screen) -> visible and aborts > 1s.
    let visibleClass = classifyWindowPlacement(onScreenBounds: [otherSpaceRect], windowFrame: otherSpaceRect, screens: sampleScreens)
    var visiblePlaceTracker = PostUnhideTracker(screens: sampleScreens)
    let visAbort = visiblePlaceTracker.step(axFrame: otherSpaceRect, onScreenBounds: [otherSpaceRect], dtMs: 1100.0)
    let visiblePlaceOk = (visibleClass == .visible)
        && visAbort == .abortOnScreen
        && visiblePlaceTracker.confirmedPlacement == .visible
    if !visiblePlaceOk { allPassed = false }
    results.append([
        "name": "placement_classify_visible",
        "expected": "visible_and_aborts_over_1s",
        "actual": visiblePlaceOk ? "visible_and_aborts_over_1s" : "cls=\(String(describing: visibleClass)),act=\(visAbort.rawValue)",
        "ok": visiblePlaceOk,
    ])

    // Selftest E02i (10): other_space turns visible mid-check -> stops sequence and marks remaining checks untested.
    var midRunOnScreen: [CGRect] = []
    var midRunVisited: [String] = []
    let midRunOut = runQuietCheckSequence(
        [
            ("quietWebClick", {
                midRunVisited.append("quietWebClick")
                midRunOnScreen = [otherSpaceRect] // window becomes visible mid-run
                return makeQuietCheckEntry(verdict: .untested, reason: "窗口在另一个桌面，点击送不到")
            }),
            ("quietEditorClick", {
                midRunVisited.append("quietEditorClick")
                return makeQuietCheckEntry(verdict: .passed, reason: "ok")
            }),
            ("quietResize", {
                midRunVisited.append("quietResize")
                return makeQuietCheckEntry(verdict: .passed, reason: "ok")
            }),
        ],
        shouldStop: {
            shouldStopForMidRunPlacement(
                onScreenBounds: midRunOnScreen,
                windowFrame: otherSpaceRect,
                screens: sampleScreens
            )
        },
        stopReason: { "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试" }
    )
    let midRunStopBefore = !shouldStopForMidRunPlacement(onScreenBounds: [], windowFrame: otherSpaceRect, screens: sampleScreens)
    let midRunStopAfter = shouldStopForMidRunPlacement(onScreenBounds: [otherSpaceRect], windowFrame: otherSpaceRect, screens: sampleScreens)
    let midRunOk = midRunStopBefore
        && midRunStopAfter
        && midRunVisited == ["quietWebClick"]
        && (midRunOut["quietEditorClick"] as? [String: Any])?["result"] as? String == "没测"
        && (midRunOut["quietResize"] as? [String: Any])?["result"] as? String == "没测"
    if !midRunOk { allPassed = false }
    results.append([
        "name": "placement_other_space_turns_visible_mid_run_stops",
        "expected": "stops_after_becoming_visible",
        "actual": midRunOk ? "stops_after_becoming_visible" : "visited=\(midRunVisited.joined(separator: ","))",
        "ok": midRunOk,
    ])

    // Selftest E02i (11): dialog text strips home/local paths and truncates to 400 chars.
    let longDialog = "Alert at \(NSHomeDirectory())/secret/proj.concat " + String(repeating: "x", count: 500)
    let sanitizedDialog = sanitizeDialogText(longDialog, maxChars: 400)
    let dialogSanitizeOk = sanitizedDialog.count == 400
        && !sanitizedDialog.contains(NSHomeDirectory())
        && !sanitizedDialog.contains("/Users/")
    if !dialogSanitizeOk { allPassed = false }
    results.append([
        "name": "dialog_text_sanitized_and_truncated_400",
        "expected": "400_chars_without_local_paths",
        "actual": "len=\(sanitizedDialog.count)",
        "ok": dialogSanitizeOk,
    ])

    // Selftest E12 (1-4): real-machine clipped measurements (all four must fail as clipped 60pt / 56pt).
    let realClippedCases: [(String, CGFloat, CGFloat, CGFloat, CGFloat)] = [
        ("editor_bounds_real_1220x664_clipped", 1220, 664, 1280, 720),
        ("editor_bounds_real_1280x720_clipped", 1280, 720, 1340, 776),
        ("editor_bounds_real_1440x900_clipped", 1440, 900, 1500, 956),
        ("editor_bounds_real_1600x1000_clipped", 1600, 1000, 1660, 1056),
    ]
    for (caseName, winW, winH, rootMaxX, rootMaxY) in realClippedCases {
        let winRect = CGRect(x: 100, y: 80, width: winW, height: winH)
        let rootRect = CGRect(x: winRect.minX + 60, y: winRect.minY + 56, width: rootMaxX - 60, height: rootMaxY - 56)
        let verdict = judgeEditorBoundsInWindow(windowFrame: winRect, editorRootFrame: rootRect)
        let caseOk = !verdict.ok
            && verdict.clipped
            && verdict.overflowRightPt == 60.0
            && verdict.overflowBottomPt == 56.0
            && verdict.detail == "右边切掉 60 点、底下切掉 56 点"
        if !caseOk { allPassed = false }
        results.append([
            "name": caseName,
            "expected": "clipped_60_56",
            "actual": "ok=\(verdict.ok),r=\(String(describing: verdict.overflowRightPt)),b=\(String(describing: verdict.overflowBottomPt)),detail=\(verdict.detail)",
            "ok": caseOk,
        ])
    }

    // Selftest E12 (5): fixed layout (1280x720 window, editor root 60,56, 1220x664) must pass.
    let fixedWinRect = CGRect(x: 100, y: 80, width: 1280, height: 720)
    let fixedRootRect = CGRect(x: 160, y: 136, width: 1220, height: 664)
    let fixedVerdict = judgeEditorBoundsInWindow(windowFrame: fixedWinRect, editorRootFrame: fixedRootRect)
    let fixedBoundsOk = fixedVerdict.ok
        && !fixedVerdict.clipped
        && !fixedVerdict.underfilled
        && fixedVerdict.overflowRightPt == 0.0
        && fixedVerdict.overflowBottomPt == 0.0
    if !fixedBoundsOk { allPassed = false }
    results.append([
        "name": "editor_bounds_fixed_1280x720_passes",
        "expected": "pass_0_0",
        "actual": "ok=\(fixedVerdict.ok),r=\(String(describing: fixedVerdict.overflowRightPt)),b=\(String(describing: fixedVerdict.overflowBottomPt))",
        "ok": fixedBoundsOk,
    ])

    // Selftest E12 (6): underfilled editor root (>1pt short of window) must fail.
    let underRootRect = CGRect(x: 160, y: 136, width: 1210, height: 654)
    let underVerdict = judgeEditorBoundsInWindow(windowFrame: fixedWinRect, editorRootFrame: underRootRect)
    let underOk = !underVerdict.ok
        && !underVerdict.clipped
        && underVerdict.underfilled
        && underVerdict.overflowRightPt == -10.0
        && underVerdict.overflowBottomPt == -10.0
    if !underOk { allPassed = false }
    results.append([
        "name": "editor_bounds_underfilled_fails",
        "expected": "underfilled_-10_-10",
        "actual": "ok=\(underVerdict.ok),r=\(String(describing: underVerdict.overflowRightPt)),b=\(String(describing: underVerdict.overflowBottomPt))",
        "ok": underOk,
    ])

    // Selftest E12 (7): selectEditorRootFrame picks direct AXGroup near (60, 56), ignoring (0, 0) groups.
    let pickedRoot = selectEditorRootFrame(
        windowFrame: fixedWinRect,
        directChildren: [
            AXChildSnapshot(role: "AXGroup", frame: fixedWinRect),
            AXChildSnapshot(role: "AXButton", frame: CGRect(x: 160, y: 136, width: 1220, height: 664)),
            AXChildSnapshot(role: "AXGroup", frame: fixedRootRect),
        ]
    )
    let selectRootOk = pickedRoot == fixedRootRect
    if !selectRootOk { allPassed = false }
    results.append([
        "name": "editor_root_selection_picks_inset_axgroup",
        "expected": "1220x664_at_60_56",
        "actual": String(describing: pickedRoot),
        "ok": selectRootOk,
    ])

    // Selftest E12 (8): startup window self-shrink (1280x720 -> 1220x664) fails; stable within 1pt passes.
    let shrinkBad = judgeStartupWindowShrink(
        initialSize: CGSize(width: 1280, height: 720),
        afterSize: CGSize(width: 1220, height: 664)
    )
    let shrinkGood = judgeStartupWindowShrink(
        initialSize: CGSize(width: 1460, height: 956),
        afterSize: CGSize(width: 1460, height: 955.5)
    )
    let startupShrinkSelftestOk = !shrinkBad.ok
        && shrinkBad.shrank
        && shrinkBad.deltaWidthPt == -60.0
        && shrinkBad.deltaHeightPt == -56.0
        && shrinkGood.ok
        && !shrinkGood.shrank
    if !startupShrinkSelftestOk { allPassed = false }
    results.append([
        "name": "startup_window_shrink_detection",
        "expected": "shrink_fails_stable_passes",
        "actual": "badOk=\(shrinkBad.ok),goodOk=\(shrinkGood.ok)",
        "ok": startupShrinkSelftestOk,
    ])

    // Selftest E13 (1): real-machine mismatch (requested 1440x900, actual 1280x900) must be "没测到" and never "贴合窗口".
    let mismatchActual = CGRect(x: 640, y: 80, width: 1280, height: 900)
    let mismatchRoot = CGRect(x: 700, y: 136, width: 1220, height: 844)
    let mismatchVerdict = judgeResizeSizeResult(
        requestedSize: CGSize(width: 1440, height: 900),
        actualWindowFrame: mismatchActual,
        editorRootFrame: mismatchRoot
    )
    let mismatchOk = mismatchVerdict.status == .untested
        && !mismatchVerdict.tested
        && !mismatchVerdict.sizeMatched
        && mismatchVerdict.detail.contains("1440×900")
        && mismatchVerdict.detail.contains("1280×900")
        && !mismatchVerdict.detail.contains("贴合窗口")
    if !mismatchOk { allPassed = false }
    results.append([
        "name": "resize_size_mismatch_real_1440x900_actual_1280x900_untested",
        "expected": "untested_without_fit_claim",
        "actual": "status=\(mismatchVerdict.status.rawValue),detail=\(mismatchVerdict.detail)",
        "ok": mismatchOk,
    ])

    // Selftest E13 (2): waitForEditorRootFrame reads 3 times (nil, nil, rect) => found; and stabilizes on 4th read.
    let expectedWaitRect = CGRect(x: 60, y: 81, width: 1220, height: 664)
    var fakeClock3 = 0
    var idx3 = 0
    let samples3: [CGRect?] = [nil, nil, expectedWaitRect]
    let wait3 = waitForEditorRootFrame(
        maxWaitMs: 300,
        pollIntervalMs: 100,
        requiredStableReads: 2,
        poll: {
            let v = idx3 < samples3.count ? samples3[idx3] : nil
            idx3 += 1
            return v
        },
        sleepMs: { fakeClock3 += $0 },
        nowMs: { fakeClock3 }
    )
    var fakeClock4 = 0
    var idx4 = 0
    let samples4: [CGRect?] = [nil, nil, expectedWaitRect, expectedWaitRect]
    let wait4 = waitForEditorRootFrame(
        maxWaitMs: 3000,
        pollIntervalMs: 100,
        requiredStableReads: 2,
        poll: {
            let v = idx4 < samples4.count ? samples4[idx4] : expectedWaitRect
            idx4 += 1
            return v
        },
        sleepMs: { fakeClock4 += $0 },
        nowMs: { fakeClock4 }
    )
    let waitFoundThirdOk = wait3.found
        && wait3.frame == expectedWaitRect
        && wait3.attempts == 3
        && wait3.waitedMs == 300
        && wait4.found
        && wait4.stable
        && wait4.frame == expectedWaitRect
        && wait4.attempts == 4
        && wait4.waitedMs == 400
    if !waitFoundThirdOk { allPassed = false }
    results.append([
        "name": "resize_editor_root_wait_found_on_third_read",
        "expected": "found_on_3rd_and_stable_on_4th",
        "actual": "w3=(found=\(wait3.found),att=\(wait3.attempts),ms=\(wait3.waitedMs)),w4=(found=\(wait4.found),stable=\(wait4.stable),att=\(wait4.attempts),ms=\(wait4.waitedMs))",
        "ok": waitFoundThirdOk,
    ])

    // Selftest E13 (3): waitForEditorRootFrame always nil up to 3000ms => not found with timeout summary.
    var fakeClockTimeout = 0
    let waitTimeout = waitForEditorRootFrame(
        maxWaitMs: 3000,
        pollIntervalMs: 100,
        requiredStableReads: 2,
        poll: { nil },
        sleepMs: { fakeClockTimeout += $0 },
        nowMs: { fakeClockTimeout }
    )
    let waitTimeoutOk = !waitTimeout.found
        && !waitTimeout.stable
        && waitTimeout.frame == nil
        && waitTimeout.waitedMs == 3000
        && waitTimeout.attempts == 30
        && waitTimeout.lastSeenSummary.contains("3000 ms")
        && waitTimeout.lastSeenSummary.contains("最后一次读到：无")
    if !waitTimeoutOk { allPassed = false }
    results.append([
        "name": "resize_editor_root_wait_always_missing_timeout",
        "expected": "not_found_after_3000ms",
        "actual": "found=\(waitTimeout.found),ms=\(waitTimeout.waitedMs),att=\(waitTimeout.attempts),summary=\(waitTimeout.lastSeenSummary)",
        "ok": waitTimeoutOk,
    ])

    // Selftest E13 (4): all three sizes tested & fit => overall passed ("过").
    let allThreeVerdicts: [ResizeSizeVerdict] = [
        (1280.0, 720.0),
        (1440.0, 900.0),
        (1600.0, 1000.0),
    ].map { (w, h) in
        let wr = CGRect(x: 0, y: 25, width: w, height: h)
        let rr = CGRect(x: 60, y: 81, width: w - 60, height: h - 56)
        return judgeResizeSizeResult(requestedSize: CGSize(width: w, height: h), actualWindowFrame: wr, editorRootFrame: rr)
    }
    let allThreeOverall = judgeQuietResizeOverall(sizeVerdicts: allThreeVerdicts, restoreDiff: 0.0)
    let allThreeOk = allThreeOverall.verdict == .passed
        && allThreeOverall.testedSizes == ["1280×720", "1440×900", "1600×1000"]
        && allThreeOverall.untestedSizes.isEmpty
        && allThreeOverall.editorBoundsOk == true
    if !allThreeOk { allPassed = false }
    results.append([
        "name": "resize_all_three_sizes_tested_and_fit_passes",
        "expected": "overall_passed_all_3",
        "actual": "verdict=\(allThreeOverall.verdict.rawValue),tested=\(allThreeOverall.testedSizes.joined(separator: ","))",
        "ok": allThreeOk,
    ])

    // Selftest E13 (5): screen too small for 1600x1000 => marked "这块屏幕放不下" (untested), not failed; partial pass & none-tested => untested.
    let smallScreenAvail = CGSize(width: 1512, height: 906)
    let tooSmallVerdict = judgeResizeSizeResult(
        requestedSize: CGSize(width: 1600, height: 1000),
        actualWindowFrame: nil,
        editorRootFrame: nil,
        screenVisibleSize: smallScreenAvail
    )
    let partialOverall = judgeQuietResizeOverall(
        sizeVerdicts: [allThreeVerdicts[0], allThreeVerdicts[1], tooSmallVerdict],
        restoreDiff: 0.0
    )
    let noneOverall = judgeQuietResizeOverall(
        sizeVerdicts: [mismatchVerdict, tooSmallVerdict],
        restoreDiff: nil
    )
    let screenTooSmallOk = tooSmallVerdict.status == .untested
        && tooSmallVerdict.screenTooSmall
        && tooSmallVerdict.detail.contains("这块屏幕放不下")
        && partialOverall.verdict == .passed
        && partialOverall.testedSizes == ["1280×720", "1440×900"]
        && partialOverall.untestedSizes == ["1600×1000"]
        && noneOverall.verdict == .untested
        && noneOverall.testedSizes.isEmpty
    if !screenTooSmallOk { allPassed = false }
    results.append([
        "name": "resize_screen_too_small_and_none_tested_verdicts",
        "expected": "too_small_untested_partial_pass_none_untested",
        "actual": "tooSmall=\(tooSmallVerdict.detail),partial=\(partialOverall.verdict.rawValue),none=\(noneOverall.verdict.rawValue)",
        "ok": screenTooSmallOk,
    ])

    // Selftest E13 (6): chooseQuietResizeOrigin moves other_space window so 1600x1000 fits (or top-left if smaller), never moves offscreen window onto screen.
    let screen1920 = CGRect(x: 0, y: 25, width: 1920, height: 1055)
    let screen1440 = CGRect(x: 0, y: 25, width: 1440, height: 875)
    let offPt = CGPoint(x: 3920, y: 80)
    let movedOn1920 = chooseQuietResizeOrigin(
        windowFrame: CGRect(x: 640, y: 80, width: 1280, height: 720),
        isOtherSpace: true,
        offOrigin: offPt,
        visibleFrame: screen1920
    )
    let movedOn1440 = chooseQuietResizeOrigin(
        windowFrame: CGRect(x: 200, y: 100, width: 1280, height: 720),
        isOtherSpace: true,
        offOrigin: offPt,
        visibleFrame: screen1440
    )
    let keptOffscreen = chooseQuietResizeOrigin(
        windowFrame: CGRect(x: 3920, y: 80, width: 1280, height: 720),
        isOtherSpace: false,
        offOrigin: offPt,
        visibleFrame: screen1920
    )
    let originOk = movedOn1920 == CGPoint(x: 0, y: 25)
        && movedOn1920.x + 1600 <= screen1920.maxX
        && movedOn1920.y + 1000 <= screen1920.maxY
        && movedOn1440 == CGPoint(x: 0, y: 25)
        && keptOffscreen == offPt
    if !originOk { allPassed = false }
    results.append([
        "name": "resize_origin_repositioned_other_space_and_keeps_offscreen",
        "expected": "1920->(0,25),1440->(0,25),offscreen->offOrigin",
        "actual": "1920=\(movedOn1920),1440=\(movedOn1440),off=\(keptOffscreen)",
        "ok": originOk,
    ])

    return (allPassed ? 0 : 1, [
        "selftest": true,
        "ok": allPassed,
        "cases": results,
    ])
}

func topOnScreenWindowOwnerPID() -> pid_t? {
    guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else {
        return nil
    }
    for entry in list {
        let layer = (entry[kCGWindowLayer as String] as? NSNumber)?.intValue
        if layer == 0,
           let ownerPID = (entry[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value,
           ownerPID > 0 {
            return ownerPID
        }
    }
    return nil
}

func currentFrontmostSnapshot() -> FrontmostSnapshot {
    let wsPID = onMain { NSWorkspace.shared.frontmostApplication?.processIdentifier }
    let winPID = topOnScreenWindowOwnerPID()
    return FrontmostSnapshot(workspacePID: wsPID, topWindowPID: winPID)
}

func isPIDConfirmedFront(_ pid: pid_t, snapshot: FrontmostSnapshot) -> Bool {
    return snapshot.workspacePID == pid && snapshot.topWindowPID == pid
}

func currentFrontmostApp() -> NSRunningApplication? {
    let snap = currentFrontmostSnapshot()
    if let winPID = snap.topWindowPID, let app = NSRunningApplication(processIdentifier: winPID), !app.isTerminated {
        return app
    }
    if let wsPID = snap.workspacePID, let app = NSRunningApplication(processIdentifier: wsPID), !app.isTerminated {
        return app
    }
    return nil
}

func processExecutablePath(pid: pid_t) -> String? {
    guard pid > 0 else { return nil }
    var buf = [UInt8](repeating: 0, count: 4096)
    let ret = proc_pidpath(pid, &buf, UInt32(buf.count))
    if ret > 0 {
        let len = min(Int(ret), buf.count)
        return String(decoding: buf[0..<len], as: UTF8.self)
    }
    if let app = NSRunningApplication(processIdentifier: pid) {
        return app.executableURL?.path ?? app.bundleURL?.path
    }
    return nil
}

func snapshotAllProcesses(from rows: [(pid: pid_t, args: String)]? = nil) -> [pid_t: String] {
    var map: [pid_t: String] = [:]
    let source = rows ?? listProcesses()
    for row in source {
        if let exe = processExecutablePath(pid: row.pid), !exe.isEmpty {
            map[row.pid] = exe
        } else {
            map[row.pid] = row.args
        }
    }
    return map
}

func allScreenRectsQuartz() -> [CGRect] {
    return allScreenGeometriesQuartz().map { $0.frame }
}

func allScreenGeometriesQuartz() -> [ScreenGeometry] {
    return onMain {
        let primaryHeight = NSScreen.screens.first(where: { $0.frame.origin == .zero })?.frame.height
            ?? NSScreen.main?.frame.height
            ?? 900.0
        return NSScreen.screens.map { screen in
            let f = screen.frame
            let vf = screen.visibleFrame
            return ScreenGeometry(
                frame: CGRect(
                    x: f.minX,
                    y: primaryHeight - f.maxY,
                    width: f.width,
                    height: f.height
                ),
                visibleFrame: CGRect(
                    x: vf.minX,
                    y: primaryHeight - vf.maxY,
                    width: vf.width,
                    height: vf.height
                )
            )
        }
    }
}

func windowOverlapsAnyScreen(_ frame: CGRect, screens: [CGRect]) -> Bool {
    guard frame.width > 1, frame.height > 1 else { return false }
    for scr in screens {
        if frame.intersects(scr) {
            return true
        }
    }
    return false
}

func onScreenWindowBounds(for pid: pid_t) -> [CGRect] {
    guard pid > 0,
          let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else {
        return []
    }
    var out: [CGRect] = []
    for entry in list {
        guard (entry[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == pid else { continue }
        guard (entry[kCGWindowLayer as String] as? NSNumber)?.intValue == 0 else { continue }
        if let dict = entry[kCGWindowBounds as String] as? [String: Any],
           let rect = CGRect(dictionaryRepresentation: dict as CFDictionary),
           rect.width > 1, rect.height > 1 {
            out.append(rect)
        }
    }
    return out
}

func isOwnedWindowOnAnyScreen(pid: pid_t, screens: [CGRect]) -> Bool {
    return isWindowVisiblyOnAnyScreen(onScreenBounds: onScreenWindowBounds(for: pid), screens: screens)
}

func requireNonQuiet(_ action: String) {
    if isQuietMode {
        fputs("quiet_forbidden:\(action)\n", stderr)
        exit(4)
    }
}

/// Allowlisted single helper that restores the user's previous frontmost app.
func restorePreviousFrontmostApp(_ app: NSRunningApplication?) {
    if let prevApp = app, !prevApp.isTerminated {
        _ = prevApp.activate()
    }
}

struct ProbeArgs {
    var checkPrereqs = false
    var checkIdle = false
    var selftest = false
    var mode = "embed"
    var appPath = ""
    var projectPath = ""
    var studioURL = ""
    var reportURL = ""
    var logDir = ""
    var homePath = ""
    var outPath = ""
}

func parseArgs(_ raw: [String]) -> ProbeArgs {
    var parsed = ProbeArgs()
    var i = 1
    while i < raw.count {
        let arg = raw[i]
        switch arg {
        case "--check-prereqs":
            parsed.checkPrereqs = true
        case "--check-idle":
            parsed.checkIdle = true
        case "--selftest":
            parsed.selftest = true
        case "--mode" where i + 1 < raw.count:
            i += 1
            parsed.mode = raw[i]
        case "--app" where i + 1 < raw.count:
            i += 1
            parsed.appPath = raw[i]
        case "--project" where i + 1 < raw.count:
            i += 1
            parsed.projectPath = raw[i]
        case "--studio-url" where i + 1 < raw.count:
            i += 1
            parsed.studioURL = raw[i]
        case "--report-url" where i + 1 < raw.count:
            i += 1
            parsed.reportURL = raw[i]
        case "--log-dir" where i + 1 < raw.count:
            i += 1
            parsed.logDir = raw[i]
        case "--home" where i + 1 < raw.count:
            i += 1
            parsed.homePath = raw[i]
        case "--out" where i + 1 < raw.count:
            i += 1
            parsed.outPath = raw[i]
        default:
            break
        }
        i += 1
    }
    return parsed
}

func writeJSONAtomic(_ object: [String: Any], to path: String) throws {
    let data = try JSONSerialization.data(withJSONObject: object, options: [.prettyPrinted, .sortedKeys])
    let url = URL(fileURLWithPath: path)
    let dir = url.deletingLastPathComponent()
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    let tmp = dir.appendingPathComponent(".\(url.lastPathComponent).tmp")
    try data.write(to: tmp, options: [])
    _ = rename(tmp.path, url.path)
}

func hasSimplifiedPinyin() -> Bool {
    return onMain {
        guard let listRef = TISCreateInputSourceList(nil, false)?.takeRetainedValue() as? [TISInputSource] else {
            return false
        }
        for src in listRef {
            if let rawPtr = TISGetInputSourceProperty(src, kTISPropertyInputSourceID) {
                let sid = Unmanaged<CFString>.fromOpaque(rawPtr).takeUnretainedValue() as String
                if sid == "com.apple.inputmethod.SCIM.ITABC" {
                    return true
                }
            }
        }
        return false
    }
}

func currentInputSourceID() -> String? {
    return onMain {
        guard let current = TISCopyCurrentKeyboardInputSource()?.takeRetainedValue(),
              let rawPtr = TISGetInputSourceProperty(current, kTISPropertyInputSourceID) else {
            return nil
        }
        return Unmanaged<CFString>.fromOpaque(rawPtr).takeUnretainedValue() as String
    }
}

@discardableResult
func selectInputSource(id targetID: String) -> Bool {
    requireNonQuiet("selectInputSource")
    return onMain {
        guard let listRef = TISCreateInputSourceList(nil, false)?.takeRetainedValue() as? [TISInputSource] else {
            return false
        }
        for src in listRef {
            if let rawPtr = TISGetInputSourceProperty(src, kTISPropertyInputSourceID) {
                let sid = Unmanaged<CFString>.fromOpaque(rawPtr).takeUnretainedValue() as String
                if sid == targetID {
                    return TISSelectInputSource(src) == noErr
                }
            }
        }
        return false
    }
}

func selectSimplifiedPinyin() -> Bool {
    return selectInputSource(id: "com.apple.inputmethod.SCIM.ITABC")
}

func checkPrerequisites() -> ([String: Bool], [String], [Int]) {
    let axTrusted = AXIsProcessTrusted()
    let screenOk = CGPreflightScreenCaptureAccess()
    let pinyinOk = hasSimplifiedPinyin()
    let permissions: [String: Bool] = [
        "accessibility": axTrusted,
        "screenRecording": screenOk,
        "pinyin": pinyinOk,
    ]
    var missing: [String] = []
    if !axTrusted { missing.append("permission:accessibility") }
    if !screenOk { missing.append("permission:screenRecording") }
    if !pinyinOk { missing.append("permission:pinyin") }

    let scales = onMain {
        Array(Set(NSScreen.screens.map { max(1, Int(round($0.backingScaleFactor))) })).sorted()
    }
    return (permissions, missing, scales)
}

func fetchEvents(from reportURL: String) -> [[String: Any]] {
    guard !reportURL.isEmpty, let url = URL(string: reportURL) else { return [] }
    let sem = DispatchSemaphore(value: 0)
    var events: [[String: Any]] = []
    var req = URLRequest(url: url)
    req.timeoutInterval = 2.0
    URLSession.shared.dataTask(with: req) { data, _, _ in
        if let data = data,
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let list = obj["events"] as? [[String: Any]] {
            events = list
        }
        sem.signal()
    }.resume()
    _ = sem.wait(timeout: .now() + 2.5)
    return events
}

func clearEvents(at reportURL: String) {
    guard !reportURL.isEmpty, let url = URL(string: reportURL) else { return }
    let sem = DispatchSemaphore(value: 0)
    var req = URLRequest(url: url)
    req.httpMethod = "DELETE"
    req.timeoutInterval = 2.0
    URLSession.shared.dataTask(with: req) { _, _, _ in sem.signal() }.resume()
    _ = sem.wait(timeout: .now() + 2.5)
}

func sendClick(x: CGFloat, y: CGFloat) {
    requireNonQuiet("sendClick")
    let pt = CGPoint(x: x, y: y)
    let src = CGEventSource(stateID: .hidSystemState)
    CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left)?.post(tap: .cghidEventTap)
    usleep(40_000)
    CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: pt, mouseButton: .left)?.post(tap: .cghidEventTap)
    usleep(40_000)
    CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: pt, mouseButton: .left)?.post(tap: .cghidEventTap)
    usleep(120_000)
}

func sendKey(code: CGKeyCode, flags: CGEventFlags = []) {
    requireNonQuiet("sendKey")
    let src = CGEventSource(stateID: .hidSystemState)
    if let down = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: true) {
        down.flags = flags
        down.post(tap: .cghidEventTap)
    }
    usleep(35_000)
    if let up = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: false) {
        up.flags = flags
        up.post(tap: .cghidEventTap)
    }
    usleep(90_000)
}

func postClickToPID(pid: pid_t, x: CGFloat, y: CGFloat, windowID: CGWindowID? = nil) {
    let pt = CGPoint(x: x, y: y)
    let src = CGEventSource(stateID: .privateState)
    let resolvedWindowID = windowID ?? primaryWindowID(for: pid)
    if let down = CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: pt, mouseButton: .left) {
        if let wid = resolvedWindowID, wid > 0 {
            if let f91 = CGEventField(rawValue: 91) {
                down.setIntegerValueField(f91, value: Int64(wid))
            }
            if let f92 = CGEventField(rawValue: 92) {
                down.setIntegerValueField(f92, value: Int64(wid))
            }
        }
        down.postToPid(pid)
    }
    usleep(40_000)
    if let up = CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: pt, mouseButton: .left) {
        if let wid = resolvedWindowID, wid > 0 {
            if let f91 = CGEventField(rawValue: 91) {
                up.setIntegerValueField(f91, value: Int64(wid))
            }
            if let f92 = CGEventField(rawValue: 92) {
                up.setIntegerValueField(f92, value: Int64(wid))
            }
        }
        up.postToPid(pid)
    }
    usleep(140_000)
}

func postKeyToPID(pid: pid_t, code: CGKeyCode, flags: CGEventFlags = []) {
    let src = CGEventSource(stateID: .privateState)
    if let down = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: true) {
        down.flags = flags
        down.postToPid(pid)
    }
    usleep(35_000)
    if let up = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: false) {
        up.flags = flags
        up.postToPid(pid)
    }
    usleep(90_000)
}

func typeASCII(_ text: String) {
    requireNonQuiet("typeASCII")
    let map: [Character: CGKeyCode] = [
        "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
        "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16,
        "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25,
        "7": 26, "8": 28, "0": 29, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37,
        "j": 38, "k": 40, "n": 45, "m": 46, " ": 49,
    ]
    for ch in text.lowercased() {
        if let code = map[ch] {
            sendKey(code: code)
        }
    }
}

private let cachedMainWindowLock = NSLock()
private var cachedMainWindows: [pid_t: AXUIElement] = [:]

func setCachedMainWindow(_ element: AXUIElement?, for pid: pid_t) {
    cachedMainWindowLock.lock()
    if let element = element {
        cachedMainWindows[pid] = element
    } else {
        cachedMainWindows.removeValue(forKey: pid)
    }
    cachedMainWindowLock.unlock()
}

func getCachedMainWindow(for pid: pid_t) -> AXUIElement? {
    cachedMainWindowLock.lock()
    defer { cachedMainWindowLock.unlock() }
    return cachedMainWindows[pid]
}

struct LiveAXWindowInfo {
    let element: AXUIElement
    let snapshot: AXWindowSnapshot
    let frame: CGRect
    let title: String
    let buttons: [(title: String, element: AXUIElement)]
    let dialogText: String
}

func inspectAXWindow(_ win: AXUIElement) -> LiveAXWindowInfo {
    let subrole = axStringAttr(win, kAXSubroleAttribute as CFString) ?? ""
    let title = axStringAttr(win, kAXTitleAttribute as CFString) ?? ""
    let frame = axFrame(win) ?? .zero
    var buttons: [(title: String, element: AXUIElement)] = []
    var textParts: [String] = []
    if !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
        textParts.append(title.trimmingCharacters(in: .whitespacesAndNewlines))
    }
    if subrole == "AXDialog" {
        let chromeSubroles: Set<String> = [
            "AXCloseButton", "AXMinimizeButton", "AXZoomButton", "AXFullScreenButton",
        ]
        var queue: [(AXUIElement, Int)] = [(win, 0)]
        var idx = 0
        while idx < queue.count && idx < 250 {
            let (el, depth) = queue[idx]
            idx += 1
            if depth > 0 {
                let role = axStringAttr(el, kAXRoleAttribute as CFString) ?? ""
                if role == (kAXButtonRole as String) {
                    let btnSubrole = axStringAttr(el, kAXSubroleAttribute as CFString) ?? ""
                    if !chromeSubroles.contains(btnSubrole) {
                        let btnTitle = (
                            axStringAttr(el, kAXTitleAttribute as CFString)
                            ?? axStringAttr(el, kAXDescriptionAttribute as CFString)
                            ?? ""
                        ).trimmingCharacters(in: .whitespacesAndNewlines)
                        buttons.append((title: btnTitle, element: el))
                    }
                } else if role == (kAXStaticTextRole as String) {
                    let rawText = (
                        axStringAttr(el, kAXValueAttribute as CFString)
                        ?? axStringAttr(el, kAXTitleAttribute as CFString)
                        ?? axStringAttr(el, kAXDescriptionAttribute as CFString)
                        ?? ""
                    ).trimmingCharacters(in: .whitespacesAndNewlines)
                    if !rawText.isEmpty && textParts.last != rawText {
                        textParts.append(rawText)
                    }
                }
            }
            if depth < 8 {
                for child in axChildren(el) {
                    queue.append((child, depth + 1))
                }
            }
        }
    }
    let snapshot = AXWindowSnapshot(
        subrole: subrole,
        width: frame.width,
        height: frame.height,
        buttonTitles: buttons.map { $0.title }
    )
    return LiveAXWindowInfo(
        element: win,
        snapshot: snapshot,
        frame: frame,
        title: title,
        buttons: buttons,
        dialogText: textParts.joined(separator: " ")
    )
}

func inspectAXWindows(for pid: pid_t) -> [LiveAXWindowInfo] {
    let app = AXUIElementCreateApplication(pid)
    var value: CFTypeRef?
    let err = AXUIElementCopyAttributeValue(app, kAXWindowsAttribute as CFString, &value)
    guard err == .success, let windows = value as? [AXUIElement], !windows.isEmpty else {
        return []
    }
    return windows.map { inspectAXWindow($0) }
}

func formatDialogsForLookup(_ infos: [LiveAXWindowInfo]) -> [[String: Any]] {
    var out: [[String: Any]] = []
    for info in infos where info.snapshot.subrole == "AXDialog" {
        out.append([
            "subrole": info.snapshot.subrole,
            "title": sanitizeDialogText(info.title, maxChars: 400),
            "text": sanitizeDialogText(info.dialogText, maxChars: 400),
            "buttons": info.buttons.map { sanitizeDialogText($0.title, maxChars: 400) },
            "width": round(Double(info.frame.width) * 10.0) / 10.0,
            "height": round(Double(info.frame.height) * 10.0) / 10.0,
        ])
    }
    return out
}

func findMainAXWindowElement(for pid: pid_t) -> AXUIElement? {
    let infos = inspectAXWindows(for: pid)
    guard let idx = selectMainAXWindowIndex(infos.map { $0.snapshot }) else {
        return nil
    }
    let mainEl = infos[idx].element
    setCachedMainWindow(mainEl, for: pid)
    return mainEl
}

func windowElement(for pid: pid_t) -> AXUIElement? {
    if let cached = getCachedMainWindow(for: pid) {
        var roleRef: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(cached, kAXRoleAttribute as CFString, &roleRef)
        if err != .invalidUIElement {
            return cached
        }
        setCachedMainWindow(nil, for: pid)
    }
    return findMainAXWindowElement(for: pid)
}

func windowFrame(for pid: pid_t) -> CGRect? {
    for attempt in 0..<2 {
        guard let win = windowElement(for: pid) else { return nil }
        var posRef: CFTypeRef?
        var sizeRef: CFTypeRef?
        let posErr = AXUIElementCopyAttributeValue(win, kAXPositionAttribute as CFString, &posRef)
        let sizeErr = AXUIElementCopyAttributeValue(win, kAXSizeAttribute as CFString, &sizeRef)
        if posErr == .invalidUIElement || sizeErr == .invalidUIElement {
            setCachedMainWindow(nil, for: pid)
            if attempt == 0 { continue }
            return nil
        }
        guard posErr == .success, sizeErr == .success,
              let posVal = posRef, let sizeVal = sizeRef else {
            return nil
        }
        var pos = CGPoint.zero
        var size = CGSize.zero
        AXValueGetValue(posVal as! AXValue, .cgPoint, &pos)
        AXValueGetValue(sizeVal as! AXValue, .cgSize, &size)
        return CGRect(origin: pos, size: size)
    }
    return nil
}

func setWindowFrame(pid: pid_t, origin: CGPoint, size: CGSize, settleUs: useconds_t = 250_000) -> Bool {
    var p = origin
    var s = size
    guard let pVal = AXValueCreate(.cgPoint, &p),
          let sVal = AXValueCreate(.cgSize, &s) else {
        return false
    }
    for attempt in 0..<2 {
        guard let win = windowElement(for: pid) else { return false }
        let e1 = AXUIElementSetAttributeValue(win, kAXPositionAttribute as CFString, pVal)
        let e2 = AXUIElementSetAttributeValue(win, kAXSizeAttribute as CFString, sVal)
        if e1 == .invalidUIElement || e2 == .invalidUIElement {
            setCachedMainWindow(nil, for: pid)
            if attempt == 0 { continue }
            return false
        }
        if settleUs > 0 {
            usleep(settleUs)
        }
        return e1 == .success && e2 == .success
    }
    return false
}

func axStringAttr(_ element: AXUIElement, _ attr: CFString) -> String? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, attr, &value) == .success else { return nil }
    return value as? String
}

func axBoolAttr(_ element: AXUIElement, _ attr: CFString) -> Bool? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, attr, &value) == .success else { return nil }
    return value as? Bool
}

func axChildren(_ element: AXUIElement) -> [AXUIElement] {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, kAXChildrenAttribute as CFString, &value) == .success,
          let list = value as? [AXUIElement] else {
        return []
    }
    return list
}

func axFrame(_ element: AXUIElement) -> CGRect? {
    var posRef: CFTypeRef?
    var sizeRef: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, kAXPositionAttribute as CFString, &posRef) == .success,
          AXUIElementCopyAttributeValue(element, kAXSizeAttribute as CFString, &sizeRef) == .success,
          let posVal = posRef, let sizeVal = sizeRef else {
        return nil
    }
    var pos = CGPoint.zero
    var size = CGSize.zero
    AXValueGetValue(posVal as! AXValue, .cgPoint, &pos)
    AXValueGetValue(sizeVal as! AXValue, .cgSize, &size)
    return CGRect(origin: pos, size: size)
}

func findEditorRootFrame(for pid: pid_t, windowFrame: CGRect) -> CGRect? {
    guard let win = windowElement(for: pid) else { return nil }
    let children = axChildren(win).compactMap { child -> AXChildSnapshot? in
        guard let role = axStringAttr(child, kAXRoleAttribute as CFString),
              let rect = axFrame(child) else {
            return nil
        }
        return AXChildSnapshot(role: role, frame: rect)
    }
    return selectEditorRootFrame(windowFrame: windowFrame, directChildren: children)
}

func findEditableInput(in root: AXUIElement, editorMinX: CGFloat, editorMinY: CGFloat, maxDepth: Int = 10) -> AXUIElement? {
    var queue: [(AXUIElement, Int)] = [(root, 0)]
    var idx = 0
    let textRoles: Set<String> = [
        kAXTextFieldRole as String,
        kAXTextAreaRole as String,
        kAXComboBoxRole as String,
    ]
    while idx < queue.count {
        let (el, depth) = queue[idx]
        idx += 1
        let role = axStringAttr(el, kAXRoleAttribute as CFString) ?? ""
        if textRoles.contains(role) && (axBoolAttr(el, kAXEnabledAttribute as CFString) ?? true) {
            if let rect = axFrame(el), rect.width >= 20, rect.height >= 12,
               rect.midX >= editorMinX, rect.midY >= editorMinY {
                return el
            }
        }
        if depth < maxDepth {
            for child in axChildren(el) {
                queue.append((child, depth + 1))
            }
        }
    }
    return nil
}

func tryOpenEditorTextInput(pid: pid_t, windowEl: AXUIElement, editorMinX: CGFloat, editorMinY: CGFloat) -> AXUIElement? {
    let keywords = ["字幕", "标题", "文本", "重命名", "caption", "subtitle", "title", "text", "rename"]
    var roots: [AXUIElement] = [windowEl]
    let app = AXUIElementCreateApplication(pid)
    var menuBarRef: CFTypeRef?
    if AXUIElementCopyAttributeValue(app, kAXMenuBarAttribute as CFString, &menuBarRef) == .success,
       let menuBar = menuBarRef {
        roots.append(menuBar as! AXUIElement)
    }

    var queue: [(AXUIElement, Int)] = roots.map { ($0, 0) }
    var idx = 0
    let actionRoles: Set<String> = [kAXButtonRole as String, kAXMenuItemRole as String]
    while idx < queue.count && idx < 400 {
        let (el, depth) = queue[idx]
        idx += 1
        let role = axStringAttr(el, kAXRoleAttribute as CFString) ?? ""
        if actionRoles.contains(role) && (axBoolAttr(el, kAXEnabledAttribute as CFString) ?? true) {
            let label = [
                axStringAttr(el, kAXTitleAttribute as CFString) ?? "",
                axStringAttr(el, kAXDescriptionAttribute as CFString) ?? "",
            ].joined(separator: " ").lowercased()
            if !label.isEmpty && keywords.contains(where: { label.contains($0) }) {
                if role == (kAXButtonRole as String) {
                    if let rect = axFrame(el), rect.midX < editorMinX || rect.midY < editorMinY {
                        continue
                    }
                }
                if AXUIElementPerformAction(el, kAXPressAction as CFString) == .success {
                    usleep(400_000)
                    if let input = findEditableInput(in: windowEl, editorMinX: editorMinX, editorMinY: editorMinY) {
                        return input
                    }
                }
            }
        }
        if depth < 8 {
            for child in axChildren(el) {
                queue.append((child, depth + 1))
            }
        }
    }
    return nil
}

func scaleForFrame(_ frame: CGRect) -> CGFloat {
    let center = CGPoint(x: frame.midX, y: frame.midY)
    if let match = NSScreen.screens.first(where: { $0.frame.contains(center) }) {
        return max(1.0, round(match.backingScaleFactor))
    }
    return max(1.0, round(NSScreen.main?.backingScaleFactor ?? 1.0))
}

func primaryWindowID(for pid: pid_t) -> CGWindowID? {
    return primaryCGWindow(for: pid)?.windowID
}

func captureWindowPNG(windowID: CGWindowID) -> CGImage? {
    let tmp = URL(fileURLWithPath: NSTemporaryDirectory())
        .appendingPathComponent("concat-probe-\(windowID)-\(UUID().uuidString).png")
    defer { try? FileManager.default.removeItem(at: tmp) }
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
    proc.arguments = ["-l", "\(windowID)", "-x", "-o", tmp.path]
    proc.standardOutput = FileHandle.nullDevice
    proc.standardError = FileHandle.nullDevice
    do {
        try proc.run()
        proc.waitUntilExit()
        guard proc.terminationStatus == 0,
              let data = try? Data(contentsOf: tmp),
              let src = CGImageSourceCreateWithData(data as CFData, nil) else {
            return nil
        }
        return CGImageSourceCreateImageAtIndex(src, 0, nil)
    } catch {
        return nil
    }
}

func cropToEditor(_ img: CGImage?, scale: CGFloat) -> CGImage? {
    guard let img = img else { return nil }
    let leftPx = min(CGFloat(img.width), 60.0 * scale)
    let topPx = min(CGFloat(img.height), 56.0 * scale)
    let w = CGFloat(img.width) - leftPx
    let h = CGFloat(img.height) - topPx
    guard w > 10, h > 10 else { return img }
    return img.cropping(to: CGRect(x: leftPx, y: topPx, width: w, height: h)) ?? img
}

func captureEditorImage(pid: pid_t, scale: CGFloat) -> CGImage? {
    guard let wid = primaryWindowID(for: pid),
          let full = captureWindowPNG(windowID: wid) else {
        return nil
    }
    return cropToEditor(full, scale: scale)
}

func imageDiffRatio(_ before: CGImage?, _ after: CGImage?) -> Double? {
    guard let b = before?.dataProvider?.data, let a = after?.dataProvider?.data else { return nil }
    let bp = CFDataGetBytePtr(b), ap = CFDataGetBytePtr(a)
    let len = min(CFDataGetLength(b), CFDataGetLength(a))
    guard len >= 4 else { return nil }
    let pixels = len / 4
    let step = 4 * max(1, pixels / 16_000)
    var changed = 0
    var total = 0
    var idx = 0
    while idx + 2 < len {
        total += 1
        let dr = abs(Int(bp![idx]) - Int(ap![idx]))
        let dg = abs(Int(bp![idx + 1]) - Int(ap![idx + 1]))
        let db = abs(Int(bp![idx + 2]) - Int(ap![idx + 2]))
        if max(dr, max(dg, db)) > 10 {
            changed += 1
        }
        idx += step
    }
    return total > 0 ? Double(changed) / Double(total) : 0.0
}

func openLogFileHandle(at url: URL) -> FileHandle? {
    let fm = FileManager.default
    if !fm.fileExists(atPath: url.path) {
        fm.createFile(atPath: url.path, contents: nil)
    }
    return try? FileHandle(forWritingTo: url)
}

func resolveLogDirectory(logDir: String, outPath: String) -> URL {
    if !logDir.isEmpty {
        return URL(fileURLWithPath: logDir)
    }
    if !outPath.isEmpty {
        return URL(fileURLWithPath: outPath).deletingLastPathComponent()
    }
    return URL(fileURLWithPath: NSTemporaryDirectory())
        .appendingPathComponent("concat-probe-logs")
}

func launchConcat(appPath: String, projectPath: String, studioURL: String?, logDir: URL) -> Process? {
    let binary = URL(fileURLWithPath: appPath).appendingPathComponent("Contents/MacOS/concat").path
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: binary)
    var args: [String] = []
    if !projectPath.isEmpty {
        args.append(contentsOf: ["--project", projectPath])
    }
    if let url = studioURL, !url.isEmpty {
        args.append(contentsOf: ["--studio-url", url])
    }
    proc.arguments = args
    try? FileManager.default.createDirectory(at: logDir, withIntermediateDirectories: true)
    let stdoutHandle = openLogFileHandle(at: logDir.appendingPathComponent("concat.stdout.log"))
    let stderrHandle = openLogFileHandle(at: logDir.appendingPathComponent("concat.stderr.log"))
    defer {
        try? stdoutHandle?.close()
        try? stderrHandle?.close()
    }
    proc.standardOutput = stdoutHandle ?? FileHandle.nullDevice
    proc.standardError = stderrHandle ?? FileHandle.nullDevice
    do {
        try proc.run()
        return proc
    } catch {
        return nil
    }
}

enum WindowLookupSource: String {
    case ax = "ax"
    case cgWindowList = "cg_window_list"
}

struct WindowWaitResult {
    let frame: CGRect
    let source: WindowLookupSource
}

enum MainWindowWaitOutcome {
    case found(element: AXUIElement, frame: CGRect, elapsedMs: Double, dismissedReopenPrompt: Bool)
    case dialogBlocking(dialogs: [[String: Any]], elapsedMs: Double, dismissedReopenPrompt: Bool)
    case timedOut(elapsedMs: Double, dismissedReopenPrompt: Bool)
    case aborted(elapsedMs: Double, dismissedReopenPrompt: Bool)
}

func waitForMainWindow(
    pid: pid_t,
    timeoutSec: Double = 10.0,
    maxReopenPresses: Int = 2,
    abortIfExited: Bool = true,
    shouldAbort: (() -> Bool)? = nil
) -> MainWindowWaitOutcome {
    let startedAt = Date()
    var deadline = startedAt.addingTimeInterval(timeoutSec)
    var reopenPressCount = 0
    var dismissedReopenPrompt = false
    var lastReopenPressAt: Date? = nil
    let reopenCooldownSec = 1.0

    while Date() < deadline {
        let elapsedMs = max(0.0, Date().timeIntervalSince(startedAt) * 1000.0)
        if shouldAbort?() == true {
            return .aborted(elapsedMs: elapsedMs, dismissedReopenPrompt: dismissedReopenPrompt)
        }
        if abortIfExited && ownedProcessExited(pid) {
            return .aborted(elapsedMs: elapsedMs, dismissedReopenPrompt: dismissedReopenPrompt)
        }
        let infos = inspectAXWindows(for: pid)
        let decision = classifyAXWindows(infos.map { $0.snapshot })
        switch decision {
        case .mainWindow(let winIdx):
            let mainInfo = infos[winIdx]
            setCachedMainWindow(mainInfo.element, for: pid)
            return .found(
                element: mainInfo.element,
                frame: mainInfo.frame,
                elapsedMs: elapsedMs,
                dismissedReopenPrompt: dismissedReopenPrompt
            )
        case .pressReopenCancel(let winIdx, let btnIdx):
            let now = Date()
            if let lastPress = lastReopenPressAt, now.timeIntervalSince(lastPress) < reopenCooldownSec {
                break
            }
            if reopenPressCount < maxReopenPresses {
                let btnEl = infos[winIdx].buttons[btnIdx].element
                let err = AXUIElementPerformAction(btnEl, kAXPressAction as CFString)
                reopenPressCount += 1
                lastReopenPressAt = now
                if err == .success {
                    dismissedReopenPrompt = true
                    let extended = now.addingTimeInterval(timeoutSec)
                    if extended > deadline {
                        deadline = extended
                    }
                }
            } else {
                return .dialogBlocking(
                    dialogs: formatDialogsForLookup(infos),
                    elapsedMs: elapsedMs,
                    dismissedReopenPrompt: dismissedReopenPrompt
                )
            }
        case .dialogBlocking(_):
            return .dialogBlocking(
                dialogs: formatDialogsForLookup(infos),
                elapsedMs: elapsedMs,
                dismissedReopenPrompt: dismissedReopenPrompt
            )
        case .keepWaiting:
            break
        }
        usleep(100_000)
    }

    let finalElapsedMs = max(0.0, Date().timeIntervalSince(startedAt) * 1000.0)
    let finalInfos = inspectAXWindows(for: pid)
    if case .dialogBlocking(_) = classifyAXWindows(finalInfos.map { $0.snapshot }) {
        return .dialogBlocking(
            dialogs: formatDialogsForLookup(finalInfos),
            elapsedMs: finalElapsedMs,
            dismissedReopenPrompt: dismissedReopenPrompt
        )
    }
    return .timedOut(elapsedMs: finalElapsedMs, dismissedReopenPrompt: dismissedReopenPrompt)
}

func waitForWindowWithSource(
    pid: pid_t,
    timeoutSec: Double = 40.0,
    abortIfExited: Bool = false,
    shouldAbort: (() -> Bool)? = nil
) -> WindowWaitResult? {
    let deadline = Date().addingTimeInterval(timeoutSec)
    while Date() < deadline {
        if shouldAbort?() == true {
            return nil
        }
        if abortIfExited && ownedProcessExited(pid) {
            return nil
        }
        let hidden = isAppHidden(pid: pid)
        if hidden {
            if let axRect = windowFrame(for: pid),
               axRect.width >= concatMinMainWindowWidth,
               axRect.height >= concatMinMainWindowHeight {
                return WindowWaitResult(frame: axRect, source: .ax)
            }
            if let cgWin = primaryCGWindow(for: pid, appHidden: true) {
                if let axRect = windowFrame(for: pid), axRect.width > 0, axRect.height > 0 {
                    return WindowWaitResult(frame: axRect, source: .ax)
                }
                return WindowWaitResult(frame: cgWin.bounds, source: .cgWindowList)
            }
            if allCGWindows() == nil,
               let axRect = windowFrame(for: pid), axRect.width > 0, axRect.height > 0 {
                return WindowWaitResult(frame: axRect, source: .ax)
            }
        } else {
            if let frame = windowFrame(for: pid), frame.width >= 300, frame.height >= 200 {
                return WindowWaitResult(frame: frame, source: .ax)
            }
            if let cgWin = primaryCGWindow(for: pid, appHidden: false) {
                return WindowWaitResult(frame: cgWin.bounds, source: .cgWindowList)
            }
        }
        usleep(250_000)
    }
    return nil
}

func waitForAXWindow(
    pid: pid_t,
    timeoutSec: Double = 5.0,
    abortIfExited: Bool = false,
    allowSmallWhenHidden: Bool = false,
    shouldAbort: (() -> Bool)? = nil
) -> CGRect? {
    let deadline = Date().addingTimeInterval(timeoutSec)
    while Date() < deadline {
        if shouldAbort?() == true {
            return nil
        }
        if abortIfExited && ownedProcessExited(pid) {
            return nil
        }
        let acceptSmall = allowSmallWhenHidden && isAppHidden(pid: pid)
        if let frame = windowFrame(for: pid),
           acceptSmall ? (frame.width > 0 && frame.height > 0) : (frame.width >= 300 && frame.height >= 200) {
            return frame
        }
        usleep(250_000)
    }
    return nil
}

func waitForWindow(pid: pid_t, timeoutSec: Double = 40.0, abortIfExited: Bool = false) -> CGRect? {
    return waitForWindowWithSource(pid: pid, timeoutSec: timeoutSec, abortIfExited: abortIfExited)?.frame
}

func terminateOwnProcess(_ proc: Process) {
    if proc.isRunning {
        proc.terminate()
        usleep(200_000)
    }
}

func ensureOwnFrontmost(pid: pid_t) {
    requireNonQuiet("ensureOwnFrontmost")
    if !isPIDConfirmedFront(pid, snapshot: currentFrontmostSnapshot()) {
        _ = NSRunningApplication(processIdentifier: pid)?.activate()
        usleep(200_000)
    }
}

func saveImagePNG(_ image: CGImage?, to url: URL) -> Bool {
    guard let img = image else { return false }
    try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
    guard let dest = CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil) else {
        return false
    }
    CGImageDestinationAddImage(dest, img, nil)
    return CGImageDestinationFinalize(dest)
}

func isImageAllBlack(_ img: CGImage?) -> Bool {
    guard let data = img?.dataProvider?.data else { return true }
    let ptr = CFDataGetBytePtr(data)
    let len = CFDataGetLength(data)
    guard len >= 4 else { return true }
    let pixels = len / 4
    let step = 4 * max(1, pixels / 8_000)
    var idx = 0
    while idx + 2 < len {
        if Int(ptr![idx]) > 3 || Int(ptr![idx + 1]) > 3 || Int(ptr![idx + 2]) > 3 {
            return false
        }
        idx += step
    }
    return true
}

func hasSeamGap(_ img: CGImage?, scale: CGFloat) -> Bool {
    guard let img = img, let data = img.dataProvider?.data else { return false }
    let width = img.width
    let height = img.height
    let bpr = img.bytesPerRow
    let bpp = max(4, img.bitsPerPixel / 8)
    let ptr = CFDataGetBytePtr(data)
    let leftX = Int(round(60.0 * scale))
    let topY = Int(round(56.0 * scale))
    if leftX >= 2 && leftX + 2 < width && topY + 20 < height {
        var darkCount = 0
        var total = 0
        var y = topY + 10
        while y < height - 10 {
            let offset = y * bpr + leftX * bpp
            if offset + 2 < CFDataGetLength(data) {
                total += 1
                if Int(ptr![offset]) <= 2 && Int(ptr![offset + 1]) <= 2 && Int(ptr![offset + 2]) <= 2 {
                    darkCount += 1
                }
            }
            y += max(1, (height - topY) / 100)
        }
        if total > 0 && Double(darkCount) / Double(total) > 0.95 {
            return true
        }
    }
    if topY >= 2 && topY + 2 < height && leftX + 20 < width {
        var darkCount = 0
        var total = 0
        var x = leftX + 10
        while x < width - 10 {
            let offset = topY * bpr + x * bpp
            if offset + 2 < CFDataGetLength(data) {
                total += 1
                if Int(ptr![offset]) <= 2 && Int(ptr![offset + 1]) <= 2 && Int(ptr![offset + 2]) <= 2 {
                    darkCount += 1
                }
            }
            x += max(1, (width - leftX) / 100)
        }
        if total > 0 && Double(darkCount) / Double(total) > 0.95 {
            return true
        }
    }
    return false
}

func processIsAlive(_ pid: pid_t) -> Bool {
    if pid <= 0 { return false }
    if kill(pid, 0) == 0 { return true }
    return errno == EPERM
}

private func isASCIIWhitespace(_ byte: UInt8) -> Bool {
    return byte == 0x20 || byte == 0x09 || byte == 0x0D || byte == 0x0B || byte == 0x0C
}

/// Pure byte-level parser for `ps -axww -o pid=,args=` output.
/// Uses `String(decoding:as:UTF8.self)` so invalid UTF-8 bytes never drop a row or the table.
func parseProcessTable(_ data: Data) -> [(pid: pid_t, args: String)] {
    var rows: [(pid: pid_t, args: String)] = []
    for rawLine in data.split(separator: 0x0A, omittingEmptySubsequences: true) {
        let bytes = Array(rawLine)
        var start = 0
        var end = bytes.count
        while start < end && isASCIIWhitespace(bytes[start]) { start += 1 }
        while end > start && isASCIIWhitespace(bytes[end - 1]) { end -= 1 }
        guard start < end else { continue }
        var splitIdx = start
        while splitIdx < end && !isASCIIWhitespace(bytes[splitIdx]) { splitIdx += 1 }
        let pidStr = String(decoding: bytes[start..<splitIdx], as: UTF8.self)
        guard let pid = Int32(pidStr), pid > 0 else { continue }
        var argsStart = splitIdx
        while argsStart < end && isASCIIWhitespace(bytes[argsStart]) { argsStart += 1 }
        let cmdArgs = argsStart < end ? String(decoding: bytes[argsStart..<end], as: UTF8.self) : ""
        rows.append((pid, cmdArgs))
    }
    return rows
}

func isProcessListReadable(_ rows: [(pid: pid_t, args: String)], selfPID: pid_t = getpid()) -> Bool {
    return !rows.isEmpty && rows.contains(where: { $0.pid == selfPID })
}

func readProcessArgsViaSysctl(pid: pid_t) -> String? {
    guard pid > 0 else { return nil }
    var mib: [Int32] = [CTL_KERN, KERN_PROCARGS2, pid]
    var size: Int = 0
    guard sysctl(&mib, UInt32(mib.count), nil, &size, nil, 0) == 0,
          size > MemoryLayout<Int32>.size else {
        return nil
    }
    let cappedSize = min(max(size, 64), 1024 * 1024)
    var buffer = [UInt8](repeating: 0, count: cappedSize)
    var actualSize = buffer.count
    guard sysctl(&mib, UInt32(mib.count), &buffer, &actualSize, nil, 0) == 0,
          actualSize > MemoryLayout<Int32>.size else {
        return nil
    }
    var argc: Int32 = 0
    memcpy(&argc, &buffer, MemoryLayout<Int32>.size)
    guard argc > 0 else { return nil }
    var idx = MemoryLayout<Int32>.size
    while idx < actualSize && buffer[idx] != 0 {
        idx += 1
    }
    while idx < actualSize && buffer[idx] == 0 {
        idx += 1
    }
    var parts: [String] = []
    var remaining = Int(argc)
    while idx < actualSize && remaining > 0 {
        let start = idx
        while idx < actualSize && buffer[idx] != 0 {
            idx += 1
        }
        parts.append(String(decoding: buffer[start..<idx], as: UTF8.self))
        remaining -= 1
        idx += 1
    }
    return parts.isEmpty ? nil : parts.joined(separator: " ")
}

func listProcessesViaSysctl() -> [(pid: pid_t, args: String)] {
    let estimatedBytes = proc_listpids(UInt32(PROC_ALL_PIDS), 0, nil, 0)
    guard estimatedBytes > 0 else { return [] }
    let capacity = max(Int(estimatedBytes) / MemoryLayout<pid_t>.stride + 64, 128)
    var pids = [pid_t](repeating: 0, count: capacity)
    let actualBytes = proc_listpids(
        UInt32(PROC_ALL_PIDS),
        0,
        &pids,
        Int32(capacity * MemoryLayout<pid_t>.stride)
    )
    guard actualBytes > 0 else { return [] }
    let count = min(Int(actualBytes) / MemoryLayout<pid_t>.stride, capacity)
    var seen: Set<pid_t> = []
    var rows: [(pid: pid_t, args: String)] = []
    rows.reserveCapacity(count)
    for i in 0..<count {
        let pid = pids[i]
        guard pid > 0, !seen.contains(pid) else { continue }
        seen.insert(pid)
        if let cmdArgs = readProcessArgsViaSysctl(pid: pid), !cmdArgs.isEmpty {
            rows.append((pid, cmdArgs))
        } else if let exe = processExecutablePath(pid: pid), !exe.isEmpty {
            rows.append((pid, exe))
        } else {
            rows.append((pid, ""))
        }
    }
    return rows
}

func listProcessesViaPs() -> [(pid: pid_t, args: String)] {
    let tmp = URL(fileURLWithPath: NSTemporaryDirectory())
        .appendingPathComponent("concat-probe-ps-\(UUID().uuidString).txt")
    defer { try? FileManager.default.removeItem(at: tmp) }
    FileManager.default.createFile(atPath: tmp.path, contents: nil)
    guard let handle = try? FileHandle(forWritingTo: tmp) else { return [] }
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/bin/ps")
    proc.arguments = ["-axww", "-o", "pid=,args="]
    proc.standardOutput = handle
    proc.standardError = FileHandle.nullDevice
    do {
        try proc.run()
        proc.waitUntilExit()
        try? handle.close()
    } catch {
        try? handle.close()
        return []
    }
    guard proc.terminationStatus == 0, let data = try? Data(contentsOf: tmp) else { return [] }
    return parseProcessTable(data)
}

/// Prefer direct system calls (`proc_listpids`, `proc_pidpath`, `KERN_PROCARGS2`),
/// falling back to byte-decoded `/bin/ps`. Returns `nil` when empty or missing self PID.
func readProcessList() -> [(pid: pid_t, args: String)]? {
    let viaSysctl = listProcessesViaSysctl()
    if isProcessListReadable(viaSysctl) {
        return viaSysctl
    }
    let viaPs = listProcessesViaPs()
    if isProcessListReadable(viaPs) {
        return viaPs
    }
    return nil
}

func listProcesses() -> [(pid: pid_t, args: String)] {
    return readProcessList() ?? []
}

func existingConcatPIDs(appBinaryPath: String, from rows: [(pid: pid_t, args: String)]? = nil) -> Set<pid_t> {
    let target = URL(fileURLWithPath: appBinaryPath).resolvingSymlinksInPath().path
    var result: Set<pid_t> = []
    let source = rows ?? listProcesses()
    for row in source {
        let exe = processExecutablePath(pid: row.pid)
        if row.args.contains(appBinaryPath) || row.args.contains(target)
            || exe == appBinaryPath || exe == target {
            result.insert(row.pid)
        }
    }
    return result
}

func findOwnedConcatPID(
    beforePIDs: Set<pid_t>,
    appBinaryPath: String,
    projectPath: String,
    from rows: [(pid: pid_t, args: String)]
) -> pid_t? {
    let targetBin = URL(fileURLWithPath: appBinaryPath).resolvingSymlinksInPath().path
    let targetProj = URL(fileURLWithPath: projectPath).resolvingSymlinksInPath().path
    for row in rows {
        if beforePIDs.contains(row.pid) { continue }
        let exe = processExecutablePath(pid: row.pid)
        let matchesBin = row.args.contains(appBinaryPath) || row.args.contains(targetBin)
            || exe == appBinaryPath || exe == targetBin
        let matchesProj = row.args.contains(projectPath) || row.args.contains(targetProj)
        if matchesBin && matchesProj {
            return row.pid
        }
    }
    return nil
}

func findOwnedConcatPID(beforePIDs: Set<pid_t>, appBinaryPath: String, projectPath: String) -> pid_t? {
    guard let rows = readProcessList() else { return nil }
    return findOwnedConcatPID(beforePIDs: beforePIDs, appBinaryPath: appBinaryPath, projectPath: projectPath, from: rows)
}

func findOwnedConcatPIDsViaWorkspace(beforePIDs: Set<pid_t>, appPath: String) -> [pid_t] {
    let normApp = normalizePath(appPath)
    let running = onMain { NSWorkspace.shared.runningApplications }
    var matched: [pid_t] = []
    for app in running {
        let pid = app.processIdentifier
        if pid <= 0 || beforePIDs.contains(pid) { continue }
        let candidates = [app.executableURL?.path, app.bundleURL?.path]
        if candidates.contains(where: { pathMatchesApp($0, appPath: normApp) }) {
            matched.append(pid)
        }
    }
    return matched
}

@discardableResult
func dismissReopenPromptIfPresent(pid: pid_t, maxAttempts: Int = 2) -> Bool {
    guard pid > 0, processIsAlive(pid) else { return false }
    var dismissed = false
    for _ in 0..<maxAttempts {
        let infos = inspectAXWindows(for: pid)
        guard case .pressReopenCancel(let winIdx, let btnIdx) = classifyAXWindows(infos.map { $0.snapshot }) else {
            break
        }
        let btnEl = infos[winIdx].buttons[btnIdx].element
        if AXUIElementPerformAction(btnEl, kAXPressAction as CFString) == .success {
            dismissed = true
        }
        let waitEnd = Date().addingTimeInterval(0.6)
        while Date() < waitEnd {
            if !processIsAlive(pid) { return dismissed }
            let afterInfos = inspectAXWindows(for: pid)
            if case .pressReopenCancel(_, _) = classifyAXWindows(afterInfos.map { $0.snapshot }) {
                usleep(100_000)
            } else {
                return dismissed
            }
        }
    }
    return dismissed
}

@discardableResult
func terminateOwnedProcess(
    pid: pid_t,
    beforePIDs: Set<pid_t>,
    graceSec: Double = 5.0,
    onForcedQuit: (() -> Void)? = nil
) -> Bool {
    guard pid > 0, !beforePIDs.contains(pid) else { return false }
    if !processIsAlive(pid) { return true }
    _ = dismissReopenPromptIfPresent(pid: pid, maxAttempts: 2)
    let app = NSRunningApplication(processIdentifier: pid)
    let gracefulSent = app?.terminate() ?? false
    if !gracefulSent {
        _ = kill(pid, SIGTERM)
    }
    let deadline = Date().addingTimeInterval(graceSec)
    while Date() < deadline {
        if !processIsAlive(pid) { return true }
        usleep(100_000)
    }
    onForcedQuit?()
    _ = app?.forceTerminate()
    _ = kill(pid, SIGKILL)
    let killDeadline = Date().addingTimeInterval(2.0)
    while Date() < killDeadline {
        if !processIsAlive(pid) { return true }
        usleep(100_000)
    }
    return !processIsAlive(pid)
}

func offscreenOrigin() -> CGPoint {
    return onMain {
        let primaryHeight = NSScreen.screens.first(where: { $0.frame.origin == .zero })?.frame.height
            ?? NSScreen.main?.frame.height
            ?? 900.0
        var maxRight: CGFloat = 1920.0
        var minTop: CGFloat = 0.0
        for screen in NSScreen.screens {
            maxRight = max(maxRight, screen.frame.maxX)
            let top = primaryHeight - screen.frame.maxY
            minTop = min(minTop, top)
        }
        return CGPoint(x: maxRight + 2000.0, y: minTop + 80.0)
    }
}

func launchConcatQuiet(
    appPath: String,
    projectPath: String,
    studioURL: String,
    logDir: URL,
    isolatedHome: URL
) -> Bool {
    try? FileManager.default.createDirectory(at: logDir, withIntermediateDirectories: true)
    let stdoutPath = logDir.appendingPathComponent("concat.stdout.log").path
    let stderrPath = logDir.appendingPathComponent("concat.stderr.log").path
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/open")
    proc.arguments = [
        "-g", "-j", "-n", "-a", appPath,
        "--env", "HOME=\(isolatedHome.path)",
        "--env", "CONCAT_NO_ACTIVATE=1",
        "--stdout", stdoutPath,
        "--stderr", stderrPath,
        "--args",
        "--project", projectPath,
        "--studio-url", studioURL,
    ]
    proc.standardOutput = FileHandle.nullDevice
    proc.standardError = FileHandle.nullDevice
    do {
        try proc.run()
        proc.waitUntilExit()
        return proc.terminationStatus == 0
    } catch {
        return false
    }
}

func setWindowMinimized(pid: pid_t, minimized: Bool) -> Bool {
    guard let win = windowElement(for: pid) else { return false }
    let err = AXUIElementSetAttributeValue(
        win,
        kAXMinimizedAttribute as CFString,
        minimized ? kCFBooleanTrue : kCFBooleanFalse
    )
    return err == .success
}

func pressWindowCloseButton(pid: pid_t) -> Bool {
    guard let win = windowElement(for: pid) else { return false }
    var btnRef: CFTypeRef?
    guard AXUIElementCopyAttributeValue(win, kAXCloseButtonAttribute as CFString, &btnRef) == .success,
          let btn = btnRef else {
        return false
    }
    return AXUIElementPerformAction(btn as! AXUIElement, kAXPressAction as CFString) == .success
}

func postShutdownServer(studioURL: String) -> Bool {
    guard let base = URL(string: studioURL),
          var comps = URLComponents(url: base, resolvingAgainstBaseURL: false) else {
        return false
    }
    comps.path = "/__control/shutdown"
    comps.query = nil
    guard let url = comps.url else { return false }
    let sem = DispatchSemaphore(value: 0)
    var ok = false
    var req = URLRequest(url: url)
    req.httpMethod = "POST"
    req.timeoutInterval = 2.0
    URLSession.shared.dataTask(with: req) { _, resp, err in
        if err == nil, let http = resp as? HTTPURLResponse, (200..<300).contains(http.statusCode) {
            ok = true
        }
        sem.signal()
    }.resume()
    _ = sem.wait(timeout: .now() + 2.5)
    return ok
}

final class FocusWatchdog {
    private let beforeProcesses: [pid_t: String]
    private let appPath: String
    private let queue = DispatchQueue(label: "concat.probe.focus.watchdog")
    private let lock = NSLock()
    private var timer: DispatchSourceTimer?
    private var ownedPID: pid_t = 0
    private var screens: [CGRect] = []
    private var lastSnapshot: FrontmostSnapshot
    private var lastNonTargetAppPID: pid_t
    private var lastTickAt: Date = Date()
    private var totalOnScreenMs: Double = 0.0
    private var count = 0
    private var durationsMs: [Double] = []
    private var stolenPIDs: [Int] = []
    private var fatal = false
    private var blind = false
    private let onFatal: (String) -> Void

    init(
        beforeProcesses: [pid_t: String],
        appPath: String,
        initialSnapshot: FrontmostSnapshot,
        onFatal: @escaping (String) -> Void
    ) {
        self.beforeProcesses = beforeProcesses
        self.appPath = appPath
        self.lastSnapshot = initialSnapshot
        self.lastNonTargetAppPID = initialSnapshot.topWindowPID ?? initialSnapshot.workspacePID ?? 0
        self.onFatal = onFatal
    }

    func setOwnedPID(_ pid: pid_t) {
        lock.lock()
        ownedPID = pid
        lock.unlock()
    }

    func setScreens(_ rects: [CGRect]) {
        lock.lock()
        screens = rects
        lock.unlock()
    }

    func start() {
        let t = DispatchSource.makeTimerSource(queue: queue)
        t.schedule(deadline: .now() + .milliseconds(50), repeating: .milliseconds(50))
        t.setEventHandler { [weak self] in
            self?.tick()
        }
        lock.lock()
        lastTickAt = Date()
        timer = t
        lock.unlock()
        t.resume()
    }

    private func buildCurrentPaths(for snap: FrontmostSnapshot) -> [pid_t: String] {
        var map: [pid_t: String] = [:]
        for candidate in [snap.workspacePID, snap.topWindowPID] {
            if let pid = candidate, pid > 0, map[pid] == nil {
                if let exe = processExecutablePath(pid: pid) {
                    map[pid] = exe
                }
            }
        }
        return map
    }

    private func tick() {
        let now = Date()
        lock.lock()
        let prevTick = lastTickAt
        lastTickAt = now
        let prevSnap = lastSnapshot
        let restorePID = lastNonTargetAppPID
        let curOwned = ownedPID
        let curScreens = screens
        lock.unlock()

        if curOwned > 0 && !curScreens.isEmpty && processIsAlive(curOwned) {
            let bounds = onScreenWindowBounds(for: curOwned)
            if isWindowVisiblyOnAnyScreen(onScreenBounds: bounds, screens: curScreens) {
                let dtMs = max(0.0, now.timeIntervalSince(prevTick) * 1000.0)
                lock.lock()
                totalOnScreenMs += dtMs
                lock.unlock()
            }
        }

        let snap = currentFrontmostSnapshot()
        let currPaths = buildCurrentPaths(for: snap)
        let verdict = judgeFocusChange(
            before: prevSnap,
            after: snap,
            beforeProcesses: beforeProcesses,
            currentProcesses: currPaths,
            appPath: appPath
        )

        switch verdict {
        case .blind:
            lock.lock()
            blind = true
            fatal = true
            lock.unlock()
            stop()
            onFatal("quiet:watchdog_blind")
            return

        case .notStolen:
            lock.lock()
            lastSnapshot = snap
            if let nextNonTarget = snap.topWindowPID ?? snap.workspacePID, nextNonTarget > 0 {
                lastNonTargetAppPID = nextNonTarget
            }
            lock.unlock()
            return

        case .stolen:
            var intruderPID: pid_t = 0
            for candidate in [snap.workspacePID, snap.topWindowPID] {
                if let pid = candidate,
                   !beforeProcesses.keys.contains(pid),
                   pathMatchesApp(currPaths[pid], appPath: appPath) {
                    intruderPID = pid
                    break
                }
            }

            let started = Date()
            if restorePID > 0 {
                let prevApp = NSRunningApplication(processIdentifier: restorePID)
                restorePreviousFrontmostApp(prevApp)
            }
            var elapsed = Date().timeIntervalSince(started)
            var currentVerdict: FocusVerdict = .stolen
            var recoveredSnap = prevSnap
            while elapsed <= 1.0 {
                usleep(50_000)
                elapsed = Date().timeIntervalSince(started)
                let checkSnap = currentFrontmostSnapshot()
                let checkPaths = buildCurrentPaths(for: checkSnap)
                currentVerdict = judgeFocusChange(
                    before: prevSnap,
                    after: checkSnap,
                    beforeProcesses: beforeProcesses,
                    currentProcesses: checkPaths,
                    appPath: appPath
                )
                recoveredSnap = checkSnap
                if currentVerdict != .stolen {
                    break
                }
            }

            let ms = elapsed * 1000.0
            let isBlind = currentVerdict == .blind
            let isFatal = isBlind || elapsed > 1.0
            lock.lock()
            count += 1
            durationsMs.append(round(ms * 10.0) / 10.0)
            if intruderPID > 0 && !stolenPIDs.contains(Int(intruderPID)) {
                stolenPIDs.append(Int(intruderPID))
            }
            if isBlind {
                blind = true
            }
            if isFatal {
                fatal = true
            } else {
                lastSnapshot = recoveredSnap
                if let nextNonTarget = recoveredSnap.topWindowPID ?? recoveredSnap.workspacePID, nextNonTarget > 0 {
                    lastNonTargetAppPID = nextNonTarget
                }
            }
            lock.unlock()
            if isFatal {
                stop()
                onFatal(isBlind ? "quiet:watchdog_blind" : "quiet:focus_stolen")
            }
        }
    }

    func stop() {
        lock.lock()
        let active = timer
        timer = nil
        lock.unlock()
        active?.cancel()
    }

    func ensureMinimumOnScreenMs(_ ms: Double) {
        guard ms > 0 else { return }
        lock.lock()
        if ms > totalOnScreenMs {
            totalOnScreenMs = ms
        }
        lock.unlock()
    }

    func onScreenMsRounded() -> Double {
        lock.lock()
        defer { lock.unlock() }
        return round(totalOnScreenMs * 10.0) / 10.0
    }

    func stolenPIDList() -> [pid_t] {
        lock.lock()
        defer { lock.unlock() }
        return stolenPIDs.map { pid_t($0) }
    }

    func summary() -> [String: Any] {
        lock.lock()
        defer { lock.unlock() }
        return [
            "count": count,
            "durationsMs": durationsMs,
            "maxDurationMs": durationsMs.max() ?? 0.0,
            "fatal": fatal,
            "blind": blind,
            "stolenPids": stolenPIDs,
            "onScreenMs": round(totalOnScreenMs * 10.0) / 10.0,
        ]
    }
}

func runQuietProbe(args: ProbeArgs, permissions: [String: Bool]) -> (Int32, [String: Any]) {
    let appBinaryPath = URL(fileURLWithPath: args.appPath).appendingPathComponent("Contents/MacOS/concat").path
    let portableDir = URL(fileURLWithPath: args.appPath).appendingPathComponent("Contents/MacOS/portable")
    let portablePresent = isPortableDirPresent(appPath: args.appPath)
    let logDir = resolveLogDirectory(logDir: args.logDir, outPath: args.outPath)
    try? FileManager.default.createDirectory(at: logDir, withIntermediateDirectories: true)

    let stateLock = NSLock()
    var ownedPID: pid_t = 0
    var fatalReason: String? = nil
    var watchdog: FocusWatchdog? = nil
    var homeIsolated = portablePresent
    var didLaunch = false
    var leftoverPIDs: [Int] = []
    var beforePIDs: Set<pid_t> = []
    var sigSources: [DispatchSourceSignal] = []
    var crashLine: String? = nil
    var userIdleInfo: [String: Any]? = nil
    var windowLookupInfo: [String: Any]? = nil
    var topDetail: String? = nil
    var placement: WindowPlacement? = nil
    var forcedQuit = false

    func getForcedQuit() -> Bool {
        stateLock.lock()
        defer { stateLock.unlock() }
        return forcedQuit
    }

    func markForcedQuit() {
        stateLock.lock()
        forcedQuit = true
        stateLock.unlock()
    }

    func getOwnedPID() -> pid_t {
        stateLock.lock()
        defer { stateLock.unlock() }
        return ownedPID
    }

    func setOwnedPID(_ pid: pid_t) {
        stateLock.lock()
        ownedPID = pid
        stateLock.unlock()
    }

    func getFatalReason() -> String? {
        stateLock.lock()
        defer { stateLock.unlock() }
        return fatalReason
    }

    func setFatalReason(_ reason: String) {
        stateLock.lock()
        if fatalReason == nil {
            fatalReason = reason
        }
        stateLock.unlock()
    }

    func getLeftoverPIDs() -> [Int] {
        stateLock.lock()
        defer { stateLock.unlock() }
        return leftoverPIDs
    }

    func setLeftoverPIDs(_ pids: [Int]) {
        stateLock.lock()
        leftoverPIDs = pids
        stateLock.unlock()
    }

    func makeQuietPayload(
        missing: [String],
        checks: [String: Any],
        cleanedUp: Bool
    ) -> [String: Any] {
        let preAlive = beforePIDs.allSatisfy { processIsAlive($0) }
        let onScreen = watchdog?.onScreenMsRounded() ?? 0.0
        let stoleSummary = watchdog?.summary() ?? [
            "count": 0,
            "durationsMs": [],
            "maxDurationMs": 0.0,
            "fatal": missing.contains("quiet:watchdog_blind"),
            "blind": missing.contains("quiet:watchdog_blind"),
            "stolenPids": [],
            "onScreenMs": onScreen,
        ]
        var quietDict: [String: Any] = [
            "stoleFocus": stoleSummary,
            "cleanedUp": cleanedUp,
            "ownedPid": Int(getOwnedPID()),
            "leftoverPids": getLeftoverPIDs(),
            "preExistingAlive": preAlive,
            "onScreenMs": onScreen,
            "homeIsolated": homeIsolated,
            "portableDir": portablePresent,
            "forcedQuit": getForcedQuit(),
        ]
        if let placed = placement {
            quietDict["placement"] = placed.rawValue
        }
        if let crash = crashLine {
            quietDict["crash"] = crash
        }
        if let idle = userIdleInfo {
            quietDict["userIdle"] = idle
        }
        if let lookup = windowLookupInfo {
            quietDict["windowLookup"] = lookup
        }
        var payload: [String: Any] = [
            "quietMode": true,
            "permissions": permissions,
            "missing": missing,
            "checks": checks,
            "quiet": quietDict,
        ]
        if let detail = topDetail {
            payload["detail"] = detail
        }
        return payload
    }

    // Refuse to launch Concat if process table is empty or does not contain this probe.
    guard let initialRows = readProcessList() else {
        return (4, makeQuietPayload(missing: ["quiet:process_list_unreadable"], checks: [:], cleanedUp: true))
    }
    let beforeProcesses = snapshotAllProcesses(from: initialRows)
    beforePIDs = existingConcatPIDs(appBinaryPath: appBinaryPath, from: initialRows)
    for (pid, path) in beforeProcesses where pathMatchesApp(path, appPath: args.appPath) {
        beforePIDs.insert(pid)
    }

    let isolatedHome: URL
    var createdTempHome = false
    if !args.homePath.isEmpty {
        isolatedHome = URL(fileURLWithPath: args.homePath)
    } else {
        isolatedHome = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("concat-probe-home-\(UUID().uuidString)")
        createdTempHome = true
    }
    try? FileManager.default.createDirectory(
        at: isolatedHome.appendingPathComponent("Library/Application Support"),
        withIntermediateDirectories: true
    )

    func performCleanup(useWorkspaceFallback: Bool = false) -> Bool {
        watchdog?.stop()
        var cleaned = true
        var targets: Set<pid_t> = []
        let curOwned = getOwnedPID()
        if curOwned > 0 { targets.insert(curOwned) }
        if let wd = watchdog {
            for pid in wd.stolenPIDList() where pid > 0 && !beforePIDs.contains(pid) {
                targets.insert(pid)
            }
        }
        stateLock.lock()
        let launched = didLaunch
        stateLock.unlock()
        if launched && (useWorkspaceFallback || curOwned <= 0) {
            for pid in findOwnedConcatPIDsViaWorkspace(beforePIDs: beforePIDs, appPath: args.appPath) {
                targets.insert(pid)
            }
        }
        var remaining: [Int] = []
        for pid in targets.sorted() {
            if !terminateOwnedProcess(pid: pid, beforePIDs: beforePIDs, graceSec: 5.0, onForcedQuit: { markForcedQuit() }) {
                cleaned = false
                remaining.append(Int(pid))
            }
            setCachedMainWindow(nil, for: pid)
        }
        setLeftoverPIDs(remaining)
        if remaining.isEmpty && beforePIDs.isEmpty {
            let wsRunning = findOwnedConcatPIDsViaWorkspace(beforePIDs: [], appPath: args.appPath)
            if let rows = readProcessList() {
                let psRunning = existingConcatPIDs(appBinaryPath: appBinaryPath, from: rows)
                let anyBundleRunning = !wsRunning.isEmpty || !psRunning.isEmpty
                _ = clearStaleStartupMarker(appPath: args.appPath, hasRunningAppProcess: anyBundleRunning)
            }
        }
        if createdTempHome {
            try? FileManager.default.removeItem(at: isolatedHome)
        }
        return cleaned
    }

    for sig in [SIGINT, SIGTERM] {
        signal(sig, SIG_IGN)
        let source = DispatchSource.makeSignalSource(signal: sig, queue: DispatchQueue.global(qos: .userInteractive))
        source.setEventHandler {
            let cleaned = performCleanup(useWorkspaceFallback: true)
            let interrupted = makeQuietPayload(missing: ["quiet:interrupted"], checks: [:], cleanedUp: cleaned)
            if !args.outPath.isEmpty {
                try? writeJSONAtomic(interrupted, to: args.outPath)
            }
            exit(sig == SIGINT ? 130 : 143)
        }
        source.resume()
        sigSources.append(source)
    }

    defer {
        for s in sigSources { s.cancel() }
        _ = performCleanup()
    }

    // Re-check user idle right before launching Concat.
    let idleVerdict = readUserIdleVerdict()
    userIdleInfo = [
        "idle": idleVerdict.isIdle,
        "secondsSinceLastInput": idleVerdict.secondsSinceLastInput.map { $0 as Any } ?? NSNull(),
        "detail": idleVerdict.detail,
    ]
    if !idleVerdict.isIdle {
        topDetail = idleVerdict.detail
        return (4, makeQuietPayload(missing: ["quiet:user_active"], checks: [:], cleanedUp: true))
    }

    // Preflight watchdog self-check: both frontmost signals must be readable before launching Concat.
    let initialSnap = currentFrontmostSnapshot()
    guard initialSnap.workspacePID != nil, initialSnap.topWindowPID != nil else {
        return (4, makeQuietPayload(missing: ["quiet:watchdog_blind"], checks: [:], cleanedUp: true))
    }

    let screens = allScreenRectsQuartz()
    let wd = FocusWatchdog(
        beforeProcesses: beforeProcesses,
        appPath: args.appPath,
        initialSnapshot: initialSnap
    ) { reason in
        let normalized = (reason == "quiet:watchdog_blind") ? "quiet:watchdog_blind" : "quiet:focus_stolen"
        setFatalReason(normalized)
        let curOwned = getOwnedPID()
        if curOwned > 0 {
            _ = terminateOwnedProcess(pid: curOwned, beforePIDs: beforePIDs, graceSec: 5.0, onForcedQuit: { markForcedQuit() })
        } else if let found = findOwnedConcatPID(beforePIDs: beforePIDs, appBinaryPath: appBinaryPath, projectPath: args.projectPath) {
            setOwnedPID(found)
            _ = terminateOwnedProcess(pid: found, beforePIDs: beforePIDs, graceSec: 5.0, onForcedQuit: { markForcedQuit() })
        } else {
            for pid in findOwnedConcatPIDsViaWorkspace(beforePIDs: beforePIDs, appPath: args.appPath) {
                _ = terminateOwnedProcess(pid: pid, beforePIDs: beforePIDs, graceSec: 5.0, onForcedQuit: { markForcedQuit() })
            }
        }
    }
    wd.setScreens(screens)
    watchdog = wd
    wd.start()

    _ = clearStaleStartupMarker(appPath: args.appPath, hasRunningAppProcess: !beforePIDs.isEmpty)

    stateLock.lock()
    didLaunch = true
    stateLock.unlock()

    guard launchConcatQuiet(
        appPath: args.appPath,
        projectPath: args.projectPath,
        studioURL: args.studioURL,
        logDir: logDir,
        isolatedHome: isolatedHome
    ) else {
        let cleaned = performCleanup(useWorkspaceFallback: true)
        let miss = getFatalReason() ?? "concat_launch_failed"
        return (4, makeQuietPayload(missing: [miss], checks: [:], cleanedUp: cleaned))
    }

    let pidDeadline = Date().addingTimeInterval(40.0)
    while Date() < pidDeadline {
        if let fatal = getFatalReason() {
            let cleaned = performCleanup(useWorkspaceFallback: true)
            return (4, makeQuietPayload(missing: [fatal], checks: [:], cleanedUp: cleaned))
        }
        guard let rows = readProcessList() else {
            setFatalReason("quiet:process_list_unreadable")
            let cleaned = performCleanup(useWorkspaceFallback: true)
            return (4, makeQuietPayload(missing: ["quiet:process_list_unreadable"], checks: [:], cleanedUp: cleaned))
        }
        if let found = findOwnedConcatPID(
            beforePIDs: beforePIDs,
            appBinaryPath: appBinaryPath,
            projectPath: args.projectPath,
            from: rows
        ) {
            setOwnedPID(found)
            wd.setOwnedPID(found)
            break
        }
        usleep(100_000)
    }
    let pid = getOwnedPID()
    guard pid > 0 else {
        let fatalBeforeCleanup = getFatalReason()
        let crashBeforeCleanup = readFatalCrashLine(logDir: logDir, portableDir: portableDir)
        let cleaned = performCleanup(useWorkspaceFallback: true)
        if let fatal = fatalBeforeCleanup {
            return (4, makeQuietPayload(missing: [fatal], checks: [:], cleanedUp: cleaned))
        }
        if let crash = crashBeforeCleanup {
            crashLine = crash
            topDetail = crash
            return (4, makeQuietPayload(missing: ["quiet:app_crashed"], checks: [:], cleanedUp: cleaned))
        }
        return (4, makeQuietPayload(missing: ["quiet:owned_pid_not_found"], checks: [:], cleanedUp: cleaned))
    }

    var windowSteps: [[String: Any]] = []
    var blockingDialogs: [[String: Any]] = []
    func saveWindowLookupWithSteps(collectFullLookup: Bool = false) {
        if collectFullLookup {
            var lookup = collectWindowLookup(pid: pid, logDir: logDir, portableDir: portableDir)
            lookup["steps"] = windowSteps
            if !blockingDialogs.isEmpty {
                lookup["dialogs"] = blockingDialogs
            }
            windowLookupInfo = lookup
            try? writeJSONAtomic(lookup, to: logDir.appendingPathComponent("window-lookup.json").path)
        } else {
            var existing = windowLookupInfo ?? [:]
            existing["steps"] = windowSteps
            if !blockingDialogs.isEmpty {
                existing["dialogs"] = blockingDialogs
            }
            windowLookupInfo = existing
        }
    }

    var startupSizeCheck: [String: Any]? = nil
    let mainWait = waitForMainWindow(
        pid: pid,
        timeoutSec: 10.0,
        maxReopenPresses: 2,
        abortIfExited: true,
        shouldAbort: { getFatalReason() != nil }
    )
    switch mainWait {
    case .found(_, let mainFrame, let elapsedMs, let dismissedReopen):
        let startupInitialFrame = windowFrame(for: pid) ?? mainFrame
        var mainStep = makeWindowStep(stage: "main_window", label: "等到主窗口", pid: pid, screens: screens, fallbackFrame: startupInitialFrame)
        mainStep["elapsedMs"] = round(elapsedMs * 10.0) / 10.0
        mainStep["dismissedReopenPrompt"] = dismissedReopen

        // Check whether the window shrinks on its own within 3 seconds after startup.
        let shrinkCheckDeadline = Date().addingTimeInterval(3.0)
        while Date() < shrinkCheckDeadline {
            if getFatalReason() != nil || ownedProcessExited(pid) {
                break
            }
            usleep(100_000)
        }
        if let fatal = getFatalReason() {
            windowSteps.append(mainStep)
            saveWindowLookupWithSteps(collectFullLookup: true)
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: [fatal], checks: [:], cleanedUp: cleaned))
        }
        if ownedProcessExited(pid) {
            windowSteps.append(mainStep)
            saveWindowLookupWithSteps()
            usleep(100_000)
            crashLine = readFatalCrashLine(logDir: logDir, portableDir: portableDir)
            topDetail = crashLine ?? "Concat 在启动稳定性观察期间已退出"
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: ["quiet:app_crashed"], checks: [:], cleanedUp: cleaned))
        }
        if let afterStartupFrame = windowFrame(for: pid) {
            let sv = judgeStartupWindowShrink(
                initialSize: startupInitialFrame.size,
                afterSize: afterStartupFrame.size
            )
            mainStep["after3sWidth"] = sv.afterWidth
            mainStep["after3sHeight"] = sv.afterHeight
            mainStep["deltaWidthPt"] = sv.deltaWidthPt
            mainStep["deltaHeightPt"] = sv.deltaHeightPt
            mainStep["startupShrank"] = sv.shrank
            mainStep["startupSizeOk"] = sv.ok
            startupSizeCheck = makeQuietCheckEntry(
                verdict: sv.ok ? .passed : .failed,
                reason: sv.detail,
                extra: [
                    "initialWidth": sv.initialWidth,
                    "initialHeight": sv.initialHeight,
                    "afterWidth": sv.afterWidth,
                    "afterHeight": sv.afterHeight,
                    "deltaWidthPt": sv.deltaWidthPt,
                    "deltaHeightPt": sv.deltaHeightPt,
                    "shrank": sv.shrank,
                ]
            )
        } else {
            mainStep["startupSizeOk"] = NSNull()
            startupSizeCheck = makeQuietCheckEntry(
                verdict: .untested,
                reason: "启动 3 秒后读不到主窗口尺寸，没测出是否自己变小"
            )
        }
        windowSteps.append(mainStep)
        saveWindowLookupWithSteps()
    case .dialogBlocking(let dialogs, let elapsedMs, let dismissedReopen):
        blockingDialogs = dialogs
        var mainStep = makeWindowStep(stage: "main_window", label: "等到主窗口", pid: pid, screens: screens)
        mainStep["elapsedMs"] = round(elapsedMs * 10.0) / 10.0
        mainStep["dismissedReopenPrompt"] = dismissedReopen
        windowSteps.append(mainStep)
        saveWindowLookupWithSteps(collectFullLookup: true)
        let cleaned = performCleanup()
        topDetail = "Concat 弹了一个框，没敢替你按"
        return (4, makeQuietPayload(missing: ["quiet:dialog_blocking"], checks: [:], cleanedUp: cleaned))
    case .aborted(let elapsedMs, let dismissedReopen):
        let exitedBeforeCleanup = ownedProcessExited(pid)
        var mainStep = makeWindowStep(stage: "main_window", label: "等到主窗口", pid: pid, screens: screens)
        mainStep["elapsedMs"] = round(elapsedMs * 10.0) / 10.0
        mainStep["dismissedReopenPrompt"] = dismissedReopen
        windowSteps.append(mainStep)
        saveWindowLookupWithSteps()
        if let fatal = getFatalReason() {
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: [fatal], checks: [:], cleanedUp: cleaned))
        }
        if exitedBeforeCleanup {
            usleep(100_000)
            crashLine = readFatalCrashLine(logDir: logDir, portableDir: portableDir)
            topDetail = crashLine ?? "Concat 窗口出现前已退出"
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: ["quiet:app_crashed"], checks: [:], cleanedUp: cleaned))
        }
        saveWindowLookupWithSteps(collectFullLookup: true)
        let cleaned = performCleanup()
        topDetail = "Concat 还开着，没认出它的窗口"
        return (4, makeQuietPayload(missing: ["quiet:window_not_seen"], checks: [:], cleanedUp: cleaned))
    case .timedOut(let elapsedMs, let dismissedReopen):
        let exitedBeforeCleanup = ownedProcessExited(pid)
        var mainStep = makeWindowStep(stage: "main_window", label: "等到主窗口", pid: pid, screens: screens)
        mainStep["elapsedMs"] = round(elapsedMs * 10.0) / 10.0
        mainStep["dismissedReopenPrompt"] = dismissedReopen
        windowSteps.append(mainStep)
        if let fatal = getFatalReason() {
            saveWindowLookupWithSteps(collectFullLookup: true)
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: [fatal], checks: [:], cleanedUp: cleaned))
        }
        if exitedBeforeCleanup {
            saveWindowLookupWithSteps()
            usleep(100_000)
            crashLine = readFatalCrashLine(logDir: logDir, portableDir: portableDir)
            topDetail = crashLine ?? "Concat 窗口出现前已退出"
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: ["quiet:app_crashed"], checks: [:], cleanedUp: cleaned))
        }
        saveWindowLookupWithSteps(collectFullLookup: true)
        let cleaned = performCleanup()
        topDetail = "Concat 还开着，没认出它的窗口"
        return (4, makeQuietPayload(missing: ["quiet:window_not_seen"], checks: [:], cleanedUp: cleaned))
    }

    guard let foundWindow = waitForWindowWithSource(
        pid: pid,
        timeoutSec: 40.0,
        abortIfExited: true,
        shouldAbort: { getFatalReason() != nil }
    ) else {
        let exitedBeforeCleanup = ownedProcessExited(pid)
        if let fatal = getFatalReason() {
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: [fatal], checks: [:], cleanedUp: cleaned))
        }
        if exitedBeforeCleanup {
            usleep(100_000)
            crashLine = readFatalCrashLine(logDir: logDir, portableDir: portableDir)
            topDetail = crashLine ?? "Concat 窗口出现前已退出"
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: ["quiet:app_crashed"], checks: [:], cleanedUp: cleaned))
        }
        var lookup = collectWindowLookup(pid: pid, logDir: logDir, portableDir: portableDir)
        lookup["steps"] = windowSteps
        windowLookupInfo = lookup
        try? writeJSONAtomic(lookup, to: logDir.appendingPathComponent("window-lookup.json").path)
        let cleaned = performCleanup()
        topDetail = "Concat 还开着，没认出它的窗口"
        return (4, makeQuietPayload(missing: ["quiet:window_not_seen"], checks: [:], cleanedUp: cleaned))
    }

    var frame = foundWindow.frame

    if foundWindow.source == .cgWindowList {
        if let axFrame = waitForAXWindow(
            pid: pid,
            timeoutSec: 5.0,
            abortIfExited: true,
            allowSmallWhenHidden: true,
            shouldAbort: { getFatalReason() != nil }
        ) {
            frame = axFrame
        } else {
            let exitedBeforeCleanup = ownedProcessExited(pid)
            if let fatal = getFatalReason() {
                let cleaned = performCleanup()
                return (4, makeQuietPayload(missing: [fatal], checks: [:], cleanedUp: cleaned))
            }
            if exitedBeforeCleanup {
                usleep(100_000)
                crashLine = readFatalCrashLine(logDir: logDir, portableDir: portableDir)
                topDetail = crashLine ?? "Concat 在等待窗口可移动时已退出"
                let cleaned = performCleanup()
                return (4, makeQuietPayload(missing: ["quiet:app_crashed"], checks: [:], cleanedUp: cleaned))
            }
            windowSteps.append(makeWindowStep(stage: "hidden", label: "藏着时", pid: pid, screens: screens, fallbackFrame: frame))
            var lookup = collectWindowLookup(pid: pid, logDir: logDir, portableDir: portableDir)
            lookup["steps"] = windowSteps
            windowLookupInfo = lookup
            try? writeJSONAtomic(lookup, to: logDir.appendingPathComponent("window-lookup.json").path)
            let cleaned = performCleanup()
            topDetail = "系统窗口表看到了 Concat 窗口，但辅助功能拿不到，无法安全移到屏幕外（未显示）"
            return (4, makeQuietPayload(missing: ["quiet:window_not_movable"], checks: [:], cleanedUp: cleaned))
        }
    }

    windowSteps.append(makeWindowStep(stage: "hidden", label: "藏着时", pid: pid, screens: screens, fallbackFrame: frame))
    saveWindowLookupWithSteps()

    let offOrigin = offscreenOrigin()
    // Move window offscreen while still hidden (from open -j).
    func isConfirmedOffscreen(requireMinSize: Bool = false) -> Bool {
        return isFrameConfirmedOffscreen(
            windowFrame(for: pid),
            onScreenBounds: onScreenWindowBounds(for: pid),
            screens: screens,
            requireMinSize: requireMinSize
        )
    }

    func ensureOffscreen(requireMinSize: Bool = false) -> Bool {
        _ = setWindowFrame(pid: pid, origin: offOrigin, size: CGSize(width: 1280, height: 720))
        usleep(350_000)
        if isConfirmedOffscreen(requireMinSize: requireMinSize) {
            return true
        }
        _ = setWindowFrame(pid: pid, origin: offOrigin, size: CGSize(width: 1280, height: 720))
        usleep(300_000)
        return isConfirmedOffscreen(requireMinSize: requireMinSize)
    }

    let movedOffscreen = ensureOffscreen(requireMinSize: false)
    windowSteps.append(makeWindowStep(stage: "after_move", label: "挪完", pid: pid, screens: screens))
    saveWindowLookupWithSteps()
    if !movedOffscreen {
        let exitedBeforeCleanup = ownedProcessExited(pid)
        if let fatal = getFatalReason() {
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: [fatal], checks: [:], cleanedUp: cleaned))
        }
        if exitedBeforeCleanup {
            usleep(100_000)
            crashLine = readFatalCrashLine(logDir: logDir, portableDir: portableDir)
            topDetail = crashLine ?? "Concat 在移到屏幕外时已退出"
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: ["quiet:app_crashed"], checks: [:], cleanedUp: cleaned))
        }
        saveWindowLookupWithSteps(collectFullLookup: true)
        let cleaned = performCleanup()
        topDetail = "Concat 窗口挪不到屏幕外，未显示"
        return (4, makeQuietPayload(missing: ["quiet:window_on_screen"], checks: [:], cleanedUp: cleaned))
    }

    // Reveal without bringing to front, then immediately re-move offscreen & expand to 1280x720
    // (no 250ms sleep), polling every 60ms up to 5 seconds until 3 consecutive confirmed-offscreen
    // >=300x200 samples. Visible on-screen exposure <= 1s that gets moved away is allowed; > 1s aborts.
    NSRunningApplication(processIdentifier: pid)?.unhide()
    windowSteps.append(makeWindowStep(stage: "after_unhide", label: "显示后", pid: pid, screens: screens))
    saveWindowLookupWithSteps()

    let expandDeadline = Date().addingTimeInterval(5.0)
    var expandedFrame: CGRect? = nil
    var driftedOnScreen = false
    var reMoveState = PostUnhideTracker(screens: screens, requiredConsecutiveReady: 3, maxOnScreenMs: 1000.0)
    var lastPollAt = Date()
    var lastObservedOnScreen = false
    while Date() < expandDeadline {
        if let fatal = getFatalReason() {
            wd.ensureMinimumOnScreenMs(reMoveState.onScreenMs)
            windowSteps.append(makeWindowStep(stage: "after_re_move", label: "再挪完", pid: pid, screens: screens))
            saveWindowLookupWithSteps(collectFullLookup: true)
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: [fatal], checks: [:], cleanedUp: cleaned))
        }
        if ownedProcessExited(pid) {
            wd.ensureMinimumOnScreenMs(reMoveState.onScreenMs)
            windowSteps.append(makeWindowStep(stage: "after_re_move", label: "再挪完", pid: pid, screens: screens))
            saveWindowLookupWithSteps()
            usleep(100_000)
            crashLine = readFatalCrashLine(logDir: logDir, portableDir: portableDir)
            topDetail = crashLine ?? "Concat 在显示后等待展开时已退出"
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: ["quiet:app_crashed"], checks: [:], cleanedUp: cleaned))
        }
        let now = Date()
        let dtMs = max(0.0, now.timeIntervalSince(lastPollAt) * 1000.0)
        lastPollAt = now
        let curAX = windowFrame(for: pid)
        let curOnScreen = onScreenWindowBounds(for: pid)
        let action = reMoveState.step(axFrame: curAX, onScreenBounds: curOnScreen, dtMs: dtMs)
        lastObservedOnScreen = reMoveState.lastVisibleOnScreen
        switch action {
        case .ready:
            expandedFrame = curAX
            placement = reMoveState.confirmedPlacement
        case .abortOnScreen:
            driftedOnScreen = true
            placement = .visible
        case .moveOffscreen:
            _ = setWindowFrame(pid: pid, origin: offOrigin, size: CGSize(width: 1280, height: 720), settleUs: 0)
        case .keepWaiting:
            break
        }
        if expandedFrame != nil || driftedOnScreen {
            break
        }
        usleep(60_000)
    }
    wd.ensureMinimumOnScreenMs(reMoveState.onScreenMs)

    if driftedOnScreen || lastObservedOnScreen || isOwnedWindowOnAnyScreen(pid: pid, screens: screens) {
        placement = .visible
        let abortStep = makeWindowStep(stage: "after_re_move", label: "再挪完", pid: pid, screens: screens, fallbackFrame: reMoveState.lastAXFrame)
        NSRunningApplication(processIdentifier: pid)?.hide()
        windowSteps.append(abortStep)
        saveWindowLookupWithSteps(collectFullLookup: true)
        let cleaned = performCleanup()
        topDetail = "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试"
        return (4, makeQuietPayload(missing: ["quiet:window_on_screen"], checks: [:], cleanedUp: cleaned))
    }

    windowSteps.append(makeWindowStep(stage: "after_re_move", label: "再挪完", pid: pid, screens: screens, fallbackFrame: expandedFrame ?? reMoveState.lastAXFrame))
    saveWindowLookupWithSteps()

    guard let readyFrame = expandedFrame else {
        let exitedBeforeCleanup = ownedProcessExited(pid)
        if let fatal = getFatalReason() {
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: [fatal], checks: [:], cleanedUp: cleaned))
        }
        if exitedBeforeCleanup {
            usleep(100_000)
            crashLine = readFatalCrashLine(logDir: logDir, portableDir: portableDir)
            topDetail = crashLine ?? "Concat 在显示后等待展开时已退出"
            let cleaned = performCleanup()
            return (4, makeQuietPayload(missing: ["quiet:app_crashed"], checks: [:], cleanedUp: cleaned))
        }
        if !reMoveState.everSawAXWindow {
            saveWindowLookupWithSteps(collectFullLookup: true)
            let cleaned = performCleanup()
            topDetail = "显示后 5 秒内辅助功能一直拿不到 Concat 窗口，无法移到屏幕外"
            return (4, makeQuietPayload(missing: ["quiet:window_not_movable"], checks: [:], cleanedUp: cleaned))
        }
        let lastRect = reMoveState.lastAXFrame ?? windowFrame(for: pid) ?? primaryCGWindow(for: pid, appHidden: true)?.bounds
        let lastTooSmall = lastRect.map { $0.width < 300.0 || $0.height < 200.0 } ?? true
        if !lastTooSmall {
            saveWindowLookupWithSteps(collectFullLookup: true)
            let cleaned = performCleanup()
            topDetail = "显示后 5 秒内 Concat 窗口未能稳定移到屏幕外"
            return (4, makeQuietPayload(missing: ["quiet:window_not_movable"], checks: [:], cleanedUp: cleaned))
        }
        let sizeText = lastRect.map { "\(Int(round($0.width)))×\(Int(round($0.height)))" } ?? "未知"
        saveWindowLookupWithSteps(collectFullLookup: true)
        let cleaned = performCleanup()
        topDetail = "Concat 的窗口没展开（\(sizeText)）"
        return (4, makeQuietPayload(missing: ["quiet:window_too_small"], checks: [:], cleanedUp: cleaned))
    }
    frame = readyFrame
    if frame.width < 600 || frame.height < 400 {
        if !ensureOffscreen(requireMinSize: true) {
            saveWindowLookupWithSteps(collectFullLookup: true)
            let cleaned = performCleanup()
            topDetail = "Concat 窗口出现在屏幕上，已中止"
            return (4, makeQuietPayload(missing: ["quiet:window_on_screen"], checks: [:], cleanedUp: cleaned))
        }
        if let resized = windowFrame(for: pid) {
            frame = resized
        }
    }

    // Verify isolation: portable directory beside the binary OR app.concat.editor inside isolated HOME.
    let isolatedAppData = isolatedHome.appendingPathComponent("Library/Application Support/app.concat.editor")
    if portablePresent {
        homeIsolated = true
    } else {
        let isoDeadline = Date().addingTimeInterval(5.0)
        while Date() < isoDeadline {
            if FileManager.default.fileExists(atPath: isolatedAppData.path) {
                homeIsolated = true
                break
            }
            if let fatal = getFatalReason() {
                let cleaned = performCleanup()
                return (4, makeQuietPayload(missing: [fatal], checks: [:], cleanedUp: cleaned))
            }
            if ownedProcessExited(pid) {
                usleep(100_000)
                crashLine = readFatalCrashLine(logDir: logDir, portableDir: portableDir)
                topDetail = crashLine ?? "Concat 在核对隔离目录时已退出"
                let cleaned = performCleanup()
                return (4, makeQuietPayload(missing: ["quiet:app_crashed"], checks: [:], cleanedUp: cleaned))
            }
            usleep(100_000)
        }
    }
    if !homeIsolated {
        let cleaned = performCleanup()
        return (4, makeQuietPayload(missing: ["quiet:home_not_isolated"], checks: [:], cleanedUp: cleaned))
    }

    let scale = scaleForFrame(frame)
    var checks: [String: Any] = [:]
    if let sc = startupSizeCheck {
        checks["quietStartupSize"] = sc
    }
    var missing: [String] = []
    var windowOnScreenFatal = false

    func captureFull() -> CGImage? {
        guard let wid = primaryWindowID(for: pid) else { return nil }
        return captureWindowPNG(windowID: wid)
    }

    func checkAppCrashed() -> Bool {
        if ownedProcessExited(pid) {
            usleep(100_000)
            if crashLine == nil {
                crashLine = readFatalCrashLine(logDir: logDir, portableDir: portableDir)
            }
            if topDetail == nil {
                topDetail = crashLine ?? "Concat 进程中途退出"
            }
            if !missing.contains("quiet:app_crashed") {
                missing.append("quiet:app_crashed")
            }
            return true
        }
        return false
    }

    func checkFatalFocus() -> Bool {
        if let reason = getFatalReason() {
            if !missing.contains(reason) {
                missing.append(reason)
            }
            return true
        }
        if checkAppCrashed() {
            return true
        }
        return false
    }

    func checkMidRunVisible() -> Bool {
        if shouldStopForMidRunPlacement(
            onScreenBounds: onScreenWindowBounds(for: pid),
            windowFrame: windowFrame(for: pid),
            screens: screens
        ) {
            placement = .visible
            windowOnScreenFatal = true
            if !missing.contains("quiet:window_on_screen") {
                missing.append("quiet:window_on_screen")
            }
            topDetail = "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试"
            NSRunningApplication(processIdentifier: pid)?.hide()
            _ = terminateOwnedProcess(pid: pid, beforePIDs: beforePIDs, graceSec: 5.0, onForcedQuit: { markForcedQuit() })
            return true
        }
        return false
    }

    func fatalStopReason() -> String {
        if windowOnScreenFatal {
            return "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试"
        }
        if let reason = getFatalReason() {
            return "前面步骤触发安全中止（\(reason)），本项没测"
        }
        if ownedProcessExited(pid) {
            return "前面步骤中 Concat 已退出，本项没测"
        }
        return "前面步骤触发安全中止，本项没测"
    }

    let isOtherSpace = (placement == .otherSpace)
    let otherSpaceNoClickReason = "窗口在另一个桌面，点击送不到"

    var webClickVerdict: QuietCheckVerdict = .untested
    var topWebClickOk = false
    var topWebDeltaPt = 999.0
    var leftWebClickOk = false
    var leftWebDeltaPt = 999.0
    var editorClickVerdict: QuietCheckVerdict = .untested
    var editorClickDiff: Double? = nil
    var clickBeforePath = logDir.appendingPathComponent("quiet-click-before.png").path
    var clickAfterPath = logDir.appendingPathComponent("quiet-click-after.png").path

    let orderedChecks = runQuietCheckSequence(
        [
            // 1. 点左边和上面那两条网页 (quietWebClick)
            ("quietWebClick", {
                let targetWinID = primaryWindowID(for: pid)
                clearEvents(at: args.reportURL)
                postClickToPID(pid: pid, x: frame.minX + 100.0, y: frame.minY + 28.0, windowID: targetWinID)
                usleep(200_000)
                let topEvs = fetchEvents(from: args.reportURL)
                let topHit = topEvs.first(where: { ($0["type"] as? String) == "click" })
                if let hit = topHit,
                   let cx = hit["clientX"] as? Double,
                   let cy = hit["clientY"] as? Double {
                    topWebDeltaPt = hypot(cx - 100.0, cy - 28.0)
                    topWebClickOk = topWebDeltaPt <= 2.0
                } else {
                    topWebDeltaPt = 999.0
                    topWebClickOk = false
                }

                clearEvents(at: args.reportURL)
                postClickToPID(pid: pid, x: frame.minX + 30.0, y: frame.minY + 134.0, windowID: targetWinID)
                usleep(200_000)
                let leftEvs = fetchEvents(from: args.reportURL)
                let leftHit = leftEvs.first(where: { ($0["type"] as? String) == "rail_click" })
                if let hit = leftHit,
                   let cx = hit["clientX"] as? Double,
                   let cy = hit["clientY"] as? Double {
                    leftWebDeltaPt = hypot(cx - 30.0, cy - 134.0)
                    leftWebClickOk = leftWebDeltaPt <= 2.0
                } else {
                    leftWebDeltaPt = 999.0
                    leftWebClickOk = false
                }

                if isOtherSpace && topHit == nil && leftHit == nil {
                    webClickVerdict = .untested
                    return makeQuietCheckEntry(
                        verdict: .untested,
                        reason: otherSpaceNoClickReason,
                        extra: [
                            "topWebClickOk": NSNull(),
                            "topWebDeltaPt": NSNull(),
                            "leftWebClickOk": NSNull(),
                            "leftWebDeltaPt": NSNull(),
                        ]
                    )
                }

                let bothOk = topWebClickOk && leftWebClickOk
                webClickVerdict = bothOk ? .passed : .failed
                let reason: String
                if bothOk {
                    reason = "上面和左边两条网页都能点中（顶栏偏差 \(String(format: "%.2f", topWebDeltaPt)) 点，左边偏差 \(String(format: "%.2f", leftWebDeltaPt)) 点）"
                } else {
                    let topText = topWebClickOk ? "上面点中（偏差 \(String(format: "%.2f", topWebDeltaPt)) 点）" : "上面没点中（偏差 \(String(format: "%.2f", topWebDeltaPt)) 点）"
                    let leftText = leftWebClickOk ? "左边点中（偏差 \(String(format: "%.2f", leftWebDeltaPt)) 点）" : "左边没点中（偏差 \(String(format: "%.2f", leftWebDeltaPt)) 点）"
                    reason = "\(topText)，\(leftText)"
                }
                return makeQuietCheckEntry(
                    verdict: webClickVerdict,
                    reason: reason,
                    extra: [
                        "topWebClickOk": topWebClickOk,
                        "topWebDeltaPt": topWebDeltaPt,
                        "leftWebClickOk": leftWebClickOk,
                        "leftWebDeltaPt": leftWebDeltaPt,
                    ]
                )
            }),

            // 2. 点剪辑区 (quietEditorClick)
            ("quietEditorClick", {
                let targetWinID = primaryWindowID(for: pid)
                let clickBeforeURL = logDir.appendingPathComponent("quiet-click-before.png")
                let clickAfterURL = logDir.appendingPathComponent("quiet-click-after.png")
                clickBeforePath = clickBeforeURL.path
                clickAfterPath = clickAfterURL.path
                let clickBeforeFull = captureFull()
                _ = saveImagePNG(clickBeforeFull, to: clickBeforeURL)
                let editorMinX = frame.minX + 60.0
                let editorMinY = frame.minY + 56.0
                let editorW = max(100.0, frame.width - 60.0)
                let editorH = max(100.0, frame.height - 56.0)
                postClickToPID(pid: pid, x: editorMinX + editorW * 0.25, y: editorMinY + editorH * 0.80, windowID: targetWinID)
                usleep(280_000)
                let clickAfterFull = captureFull()
                _ = saveImagePNG(clickAfterFull, to: clickAfterURL)
                let clickBeforeEditor = cropToEditor(clickBeforeFull, scale: scale)
                let clickAfterEditor = cropToEditor(clickAfterFull, scale: scale)
                if clickBeforeFull == nil || clickAfterFull == nil || isImageAllBlack(clickBeforeEditor) || isImageAllBlack(clickAfterEditor) {
                    missing.append("quiet:capture_unavailable:click")
                    editorClickVerdict = .untested
                    return makeQuietCheckEntry(
                        verdict: .untested,
                        reason: "截图为空或全黑，没测出剪辑区点击变化",
                        extra: [
                            "beforePng": clickBeforeURL.path,
                            "afterPng": clickAfterURL.path,
                        ]
                    )
                }
                let edDiff = imageDiffRatio(clickBeforeEditor, clickAfterEditor) ?? 0.0
                editorClickDiff = edDiff
                let editorOk = edDiff > 0.0005
                if !editorOk && isOtherSpace {
                    editorClickVerdict = .untested
                    return makeQuietCheckEntry(
                        verdict: .untested,
                        reason: otherSpaceNoClickReason,
                        extra: [
                            "editorClickOk": NSNull(),
                            "editorDiff": edDiff,
                            "beforePng": clickBeforeURL.path,
                            "afterPng": clickAfterURL.path,
                        ]
                    )
                }
                editorClickVerdict = editorOk ? .passed : .failed
                let reason = editorOk
                    ? "点剪辑区后画面有变化（差异 \(String(format: "%.4f", edDiff))）"
                    : "点剪辑区后画面没变化（差异 \(String(format: "%.4f", edDiff))）"
                return makeQuietCheckEntry(
                    verdict: editorClickVerdict,
                    reason: reason,
                    extra: [
                        "editorClickOk": editorOk,
                        "editorDiff": edDiff,
                        "beforePng": clickBeforeURL.path,
                        "afterPng": clickAfterURL.path,
                    ]
                )
            }),

            // 3. 放大缩小 (quietResize)
            ("quietResize", {
                let resizeBeforeURL = logDir.appendingPathComponent("quiet-resize-before.png")
                let resizeAfterURL = logDir.appendingPathComponent("quiet-resize-after.png")
                let resizeSizes: [(CGFloat, CGFloat)] = [(1280, 720), (1440, 900), (1600, 1000)]
                let screenGeometries = allScreenGeometriesQuartz()
                let resizeScreenVisible = isOtherSpace ? screenVisibleFrameForWindow(frame, screens: screenGeometries) : nil
                let resizeOrigin = chooseQuietResizeOrigin(
                    windowFrame: frame,
                    isOtherSpace: isOtherSpace,
                    offOrigin: offOrigin,
                    visibleFrame: resizeScreenVisible
                )
                if isOtherSpace && (abs(resizeOrigin.x - frame.minX) > 1.0 || abs(resizeOrigin.y - frame.minY) > 1.0) {
                    _ = setWindowFrame(pid: pid, origin: resizeOrigin, size: frame.size, settleUs: 100_000)
                    if checkMidRunVisible() {
                        return makeQuietCheckEntry(
                            verdict: .failed,
                            reason: "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试",
                            extra: [
                                "beforePng": resizeBeforeURL.path,
                                "afterPng": resizeAfterURL.path,
                            ]
                        )
                    }
                    if let movedFrame = windowFrame(for: pid) {
                        frame = movedFrame
                    }
                }
                var maxDelta = 0.0
                var clickHits = 0
                var gapFound = false
                var captureBad = false
                var sizeVerdicts: [ResizeSizeVerdict] = []
                var overflowRightPts: [Any] = []
                var overflowBottomPts: [Any] = []
                var waitMsBySize: [Int] = []
                var sizeBounds: [[String: Any]] = []
                var firstImg: CGImage? = nil
                var firstTestedSize: CGSize? = nil
                for (w, h) in resizeSizes {
                    let targetSize = CGSize(width: w, height: h)
                    if let vf = resizeScreenVisible,
                       (Double(vf.width) + 1.0 < Double(w) || Double(vf.height) + 1.0 < Double(h)) {
                        let sv = judgeResizeSizeResult(
                            requestedSize: targetSize,
                            actualWindowFrame: nil,
                            editorRootFrame: nil,
                            screenVisibleSize: vf.size,
                            boundsJudge: { judgeEditorBoundsInWindow(windowFrame: $0, editorRootFrame: $1, tolerancePt: $2) }
                        )
                        sizeVerdicts.append(sv)
                        overflowRightPts.append(NSNull())
                        overflowBottomPts.append(NSNull())
                        waitMsBySize.append(0)
                        sizeBounds.append([
                            "size": [Int(w), Int(h)],
                            "windowWidth": NSNull(),
                            "windowHeight": NSNull(),
                            "tested": false,
                            "screenTooSmall": true,
                            "sizeMatched": false,
                            "ok": NSNull(),
                            "result": sv.status.rawValue,
                            "clipped": false,
                            "underfilled": false,
                            "overflowRightPt": NSNull(),
                            "overflowBottomPt": NSNull(),
                            "waitedMs": 0,
                            "waitAttempts": 0,
                            "waitStable": false,
                            "waitSummary": "屏幕可用范围不足，未调整尺寸（等了 0 ms）",
                            "detail": sv.detail,
                        ])
                        fputs("quietResize \(Int(w))x\(Int(h)): 等了 0 ms（\(sv.detail)）\n", stderr)
                        continue
                    }
                    let setOk = setWindowFrame(pid: pid, origin: resizeOrigin, size: targetSize, settleUs: 0)
                    if checkMidRunVisible() {
                        return makeQuietCheckEntry(
                            verdict: .failed,
                            reason: "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试",
                            extra: [
                                "beforePng": resizeBeforeURL.path,
                                "afterPng": resizeAfterURL.path,
                            ]
                        )
                    }
                    if !setOk {
                        let reqLabel = "\(Int(w))×\(Int(h))"
                        let sv = ResizeSizeVerdict(
                            requestedWidth: Double(w),
                            requestedHeight: Double(h),
                            actualWidth: nil,
                            actualHeight: nil,
                            status: .untested,
                            tested: false,
                            screenTooSmall: false,
                            sizeMatched: false,
                            boundsVerdict: nil,
                            detail: "没测到（要求 \(reqLabel)，设置窗口尺寸失败）"
                        )
                        sizeVerdicts.append(sv)
                        overflowRightPts.append(NSNull())
                        overflowBottomPts.append(NSNull())
                        waitMsBySize.append(0)
                        sizeBounds.append([
                            "size": [Int(w), Int(h)],
                            "windowWidth": NSNull(),
                            "windowHeight": NSNull(),
                            "tested": false,
                            "screenTooSmall": false,
                            "sizeMatched": false,
                            "ok": NSNull(),
                            "result": sv.status.rawValue,
                            "clipped": false,
                            "underfilled": false,
                            "overflowRightPt": NSNull(),
                            "overflowBottomPt": NSNull(),
                            "waitedMs": 0,
                            "waitAttempts": 0,
                            "waitStable": false,
                            "waitSummary": "设置窗口尺寸失败（等了 0 ms）",
                            "detail": sv.detail,
                        ])
                        fputs("quietResize \(Int(w))x\(Int(h)): 等了 0 ms（设置窗口尺寸失败）\n", stderr)
                        continue
                    }
                    var latestWinFrame: CGRect? = nil
                    let waitRes = waitForEditorRootFrame(
                        maxWaitMs: 3000,
                        pollIntervalMs: 100,
                        requiredStableReads: 2,
                        poll: {
                            guard let curWin = windowFrame(for: pid) else { return nil }
                            latestWinFrame = curWin
                            return findEditorRootFrame(for: pid, windowFrame: curWin)
                        },
                        shouldAbort: {
                            checkMidRunVisible()
                        }
                    )
                    fputs("quietResize \(Int(w))x\(Int(h)): 等了 \(waitRes.waitedMs) ms（读 \(waitRes.attempts) 次，\(waitRes.found ? (waitRes.stable ? "稳定找到" : "找到") : "找不到")）\n", stderr)
                    if waitRes.aborted || windowOnScreenFatal || checkMidRunVisible() {
                        return makeQuietCheckEntry(
                            verdict: .failed,
                            reason: "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试",
                            extra: [
                                "beforePng": resizeBeforeURL.path,
                                "afterPng": resizeAfterURL.path,
                            ]
                        )
                    }
                    let actual = latestWinFrame ?? windowFrame(for: pid)
                    if let actualRect = actual {
                        frame = actualRect
                    }
                    let editorRoot = waitRes.frame
                    let sv = judgeResizeSizeResult(
                        requestedSize: targetSize,
                        actualWindowFrame: actual,
                        editorRootFrame: editorRoot,
                        screenVisibleSize: resizeScreenVisible?.size,
                        waitSummary: waitRes.lastSeenSummary,
                        boundsJudge: { judgeEditorBoundsInWindow(windowFrame: $0, editorRootFrame: $1, tolerancePt: $2) }
                    )
                    sizeVerdicts.append(sv)
                    overflowRightPts.append(sv.boundsVerdict?.overflowRightPt ?? NSNull())
                    overflowBottomPts.append(sv.boundsVerdict?.overflowBottomPt ?? NSNull())
                    waitMsBySize.append(waitRes.waitedMs)
                    var boundRow: [String: Any] = [
                        "size": [Int(w), Int(h)],
                        "windowWidth": sv.actualWidth ?? NSNull(),
                        "windowHeight": sv.actualHeight ?? NSNull(),
                        "tested": sv.tested,
                        "screenTooSmall": sv.screenTooSmall,
                        "sizeMatched": sv.sizeMatched,
                        "ok": sv.tested ? (sv.status == .passed) : NSNull(),
                        "result": sv.status.rawValue,
                        "clipped": sv.boundsVerdict?.clipped ?? false,
                        "underfilled": sv.boundsVerdict?.underfilled ?? false,
                        "overflowRightPt": sv.boundsVerdict?.overflowRightPt ?? NSNull(),
                        "overflowBottomPt": sv.boundsVerdict?.overflowBottomPt ?? NSNull(),
                        "waitedMs": waitRes.waitedMs,
                        "waitAttempts": waitRes.attempts,
                        "waitStable": waitRes.stable,
                        "waitSummary": waitRes.lastSeenSummary,
                        "detail": sv.detail,
                    ]
                    if let actualRect = actual, let rf = editorRoot {
                        boundRow["editorRoot"] = [
                            "relX": round(Double(rf.minX - actualRect.minX) * 10.0) / 10.0,
                            "relY": round(Double(rf.minY - actualRect.minY) * 10.0) / 10.0,
                            "width": round(Double(rf.width) * 10.0) / 10.0,
                            "height": round(Double(rf.height) * 10.0) / 10.0,
                        ]
                    }
                    sizeBounds.append(boundRow)
                    if !sv.tested {
                        continue
                    }
                    guard let actualRect = actual else {
                        continue
                    }
                    let img = captureFull()
                    if img == nil || isImageAllBlack(cropToEditor(img, scale: scale)) {
                        captureBad = true
                        continue
                    }
                    if firstImg == nil {
                        firstImg = img
                        firstTestedSize = targetSize
                        _ = saveImagePNG(img, to: resizeBeforeURL)
                    }
                    if hasSeamGap(img, scale: scale) {
                        gapFound = true
                    }
                    clearEvents(at: args.reportURL)
                    postClickToPID(pid: pid, x: actualRect.minX + 100.0, y: actualRect.minY + 28.0, windowID: primaryWindowID(for: pid))
                    usleep(200_000)
                    let evs = fetchEvents(from: args.reportURL)
                    if let hit = evs.first(where: { ($0["type"] as? String) == "click" }),
                       let cx = hit["clientX"] as? Double,
                       let cy = hit["clientY"] as? Double {
                        clickHits += 1
                        maxDelta = max(maxDelta, hypot(cx - 100.0, cy - 28.0))
                    } else if !isOtherSpace {
                        maxDelta = max(maxDelta, 999.0)
                    }
                }
                let restoreSize = firstTestedSize ?? CGSize(width: 1280, height: 720)
                _ = setWindowFrame(pid: pid, origin: resizeOrigin, size: restoreSize)
                usleep(400_000)
                if checkMidRunVisible() {
                    return makeQuietCheckEntry(
                        verdict: .failed,
                        reason: "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试",
                        extra: [
                            "beforePng": resizeBeforeURL.path,
                            "afterPng": resizeAfterURL.path,
                        ]
                    )
                }
                if let restored = windowFrame(for: pid) {
                    frame = restored
                }
                let restoredImg = captureFull()
                _ = saveImagePNG(restoredImg, to: resizeAfterURL)
                let anyTested = sizeVerdicts.contains { $0.tested }
                let restoreCaptureBad = anyTested && (captureBad || firstImg == nil || restoredImg == nil || isImageAllBlack(cropToEditor(restoredImg, scale: scale)))
                let restoreDiff: Double? = (anyTested && !restoreCaptureBad) ? (imageDiffRatio(firstImg, restoredImg) ?? 1.0) : nil
                let clickUntestedInOtherSpace = isOtherSpace && clickHits == 0
                let overall = judgeQuietResizeOverall(
                    sizeVerdicts: sizeVerdicts,
                    gapFound: gapFound,
                    restoreDiff: restoreDiff,
                    maxDeltaPt: clickUntestedInOtherSpace ? nil : maxDelta,
                    clickUntestedInOtherSpace: clickUntestedInOtherSpace,
                    otherSpaceNoClickReason: otherSpaceNoClickReason,
                    captureUnavailable: restoreCaptureBad
                )
                if overall.verdict == .untested {
                    if overall.testedSizes.isEmpty {
                        missing.append("quiet:resize:no_size_tested")
                    } else {
                        missing.append("quiet:capture_unavailable:resize")
                    }
                }
                var resizeExtra: [String: Any] = [
                    "sizes": resizeSizes.map { [Int($0.0), Int($0.1)] },
                    "testedSizes": overall.testedSizes,
                    "untestedSizes": overall.untestedSizes,
                    "failedSizes": overall.failedSizes,
                    "resizeOrigin": [round(Double(resizeOrigin.x) * 10.0) / 10.0, round(Double(resizeOrigin.y) * 10.0) / 10.0],
                    "waitMsBySize": waitMsBySize,
                    "maxDeltaPt": clickUntestedInOtherSpace ? NSNull() : maxDelta,
                    "clickUntested": clickUntestedInOtherSpace,
                    "gapDetected": gapFound,
                    "restoreDiff": restoreDiff ?? NSNull(),
                    "overflowRightPt": overflowRightPts,
                    "overflowBottomPt": overflowBottomPts,
                    "sizeBounds": sizeBounds,
                    "editorBoundsOk": overall.editorBoundsOk ?? NSNull(),
                    "beforePng": resizeBeforeURL.path,
                    "afterPng": resizeAfterURL.path,
                ]
                if let vf = resizeScreenVisible {
                    resizeExtra["screenVisibleSize"] = [round(Double(vf.width) * 10.0) / 10.0, round(Double(vf.height) * 10.0) / 10.0]
                }
                return makeQuietCheckEntry(
                    verdict: overall.verdict,
                    reason: overall.detail,
                    extra: resizeExtra
                )
            }),

            // 4. 失去焦点 (quietFocusLoss)
            ("quietFocusLoss", {
                let flBeforeURL = logDir.appendingPathComponent("quiet-focus-loss-before.png")
                let flAfterURL = logDir.appendingPathComponent("quiet-focus-loss-after.png")
                let prevSnap = currentFrontmostSnapshot()
                let prevPID = prevSnap.topWindowPID ?? prevSnap.workspacePID ?? 0
                let flBefore = captureFull()
                _ = saveImagePNG(flBefore, to: flBeforeURL)
                let winMainBefore = windowElement(for: pid).flatMap { axBoolAttr($0, kAXMainAttribute as CFString) }
                postClickToPID(pid: pid, x: frame.minX + frame.width * 0.5, y: frame.minY + frame.height * 0.5, windowID: primaryWindowID(for: pid))
                usleep(350_000)
                if checkAppCrashed() {
                    return makeQuietCheckEntry(
                        verdict: .failed,
                        reason: "点击后 Concat 进程退出，失去焦点未通过",
                        extra: [
                            "gainedFocus": false,
                            "lostFocus": false,
                            "alive": false,
                            "beforePng": flBeforeURL.path,
                            "afterPng": flAfterURL.path,
                        ]
                    )
                }
                let midSnap = currentFrontmostSnapshot()
                let winMainMid = windowElement(for: pid).flatMap { axBoolAttr($0, kAXMainAttribute as CFString) }
                let gainedFocus = midSnap.topWindowPID == pid
                    || midSnap.workspacePID == pid
                    || (winMainMid == true && winMainBefore != true)
                if !gainedFocus {
                    let afterImg = captureFull()
                    _ = saveImagePNG(afterImg, to: flAfterURL)
                    let afterBlack = isImageAllBlack(cropToEditor(afterImg, scale: scale))
                    return makeQuietCheckEntry(
                        verdict: .untested,
                        reason: isOtherSpace ? otherSpaceNoClickReason : "CGEvent.postToPid 没点出焦点变化，没测",
                        extra: [
                            "gainedFocus": false,
                            "lostFocus": false,
                            "alive": !ownedProcessExited(pid),
                            "editorBlack": afterBlack,
                            "beforePng": flBeforeURL.path,
                            "afterPng": flAfterURL.path,
                        ]
                    )
                }
                var clickedBack = false
                if prevPID > 0 && prevPID != pid {
                    if let prevBounds = onScreenWindowBounds(for: prevPID).first {
                        let backX = prevBounds.width > 160 ? prevBounds.minX + 120.0 : prevBounds.midX
                        let backY = prevBounds.minY + min(12.0, prevBounds.height * 0.25)
                        postClickToPID(pid: prevPID, x: backX, y: backY)
                        clickedBack = true
                    }
                }
                usleep(400_000)
                if checkAppCrashed() {
                    return makeQuietCheckEntry(
                        verdict: .failed,
                        reason: "切回原窗口后 Concat 进程退出，失去焦点未通过",
                        extra: [
                            "gainedFocus": true,
                            "lostFocus": false,
                            "alive": false,
                            "beforePng": flBeforeURL.path,
                            "afterPng": flAfterURL.path,
                        ]
                    )
                }
                let afterSnap = currentFrontmostSnapshot()
                let winMainAfter = windowElement(for: pid).flatMap { axBoolAttr($0, kAXMainAttribute as CFString) }
                let lostFocus = clickedBack
                    && afterSnap.topWindowPID != pid
                    && afterSnap.workspacePID != pid
                    && winMainAfter != true
                let afterImg = captureFull()
                _ = saveImagePNG(afterImg, to: flAfterURL)
                let alive = !ownedProcessExited(pid)
                let afterBlack = isImageAllBlack(cropToEditor(afterImg, scale: scale))
                if !lostFocus {
                    return makeQuietCheckEntry(
                        verdict: .untested,
                        reason: "点回原窗口后没看到失去焦点，没测",
                        extra: [
                            "gainedFocus": true,
                            "lostFocus": false,
                            "alive": alive,
                            "editorBlack": afterBlack,
                            "beforePng": flBeforeURL.path,
                            "afterPng": flAfterURL.path,
                        ]
                    )
                }
                let ok = alive && afterImg != nil && !afterBlack
                let reason = ok
                    ? "拿焦再失焦后存活且画面正常"
                    : "拿焦再失焦后异常（存活=\(alive)，画面黑屏=\(afterBlack)）"
                return makeQuietCheckEntry(
                    verdict: ok ? .passed : .failed,
                    reason: reason,
                    extra: [
                        "gainedFocus": true,
                        "lostFocus": true,
                        "alive": alive,
                        "editorBlack": afterBlack,
                        "beforePng": flBeforeURL.path,
                        "afterPng": flAfterURL.path,
                    ]
                )
            }),

            // 5. 往返恢复 (quietReturn)
            ("quietReturn", {
                let targetWinID = primaryWindowID(for: pid)
                let returnBeforeURL = logDir.appendingPathComponent("quiet-return-before.png")
                let returnAfterURL = logDir.appendingPathComponent("quiet-return-after.png")
                let retBefore = captureFull()
                _ = saveImagePNG(retBefore, to: returnBeforeURL)
                clearEvents(at: args.reportURL)
                postClickToPID(pid: pid, x: frame.minX + 448.0, y: frame.minY + 28.0, windowID: targetWinID) // go to /other
                usleep(450_000)
                let navAwayEvs = fetchEvents(from: args.reportURL)
                let navigatedAway = navAwayEvs.contains { ($0["type"] as? String) == "page" && ($0["path"] as? String) == "/other" }
                clearEvents(at: args.reportURL)
                postClickToPID(pid: pid, x: frame.minX + 448.0, y: frame.minY + 28.0, windowID: targetWinID) // back to /
                usleep(450_000)
                let navBackEvs = fetchEvents(from: args.reportURL)
                let navigatedBack = navBackEvs.contains { ($0["type"] as? String) == "page" && ($0["path"] as? String) == "/" }
                let afterNavImg = captureFull()
                let navBlack = isImageAllBlack(cropToEditor(afterNavImg, scale: scale))

                let minOk = setWindowMinimized(pid: pid, minimized: true)
                usleep(450_000)
                let restoreOk = setWindowMinimized(pid: pid, minimized: false)
                usleep(700_000)
                let postRestoreSafe: Bool
                if isOtherSpace {
                    postRestoreSafe = !checkMidRunVisible()
                } else {
                    postRestoreSafe = ensureOffscreen(requireMinSize: true)
                }
                if !postRestoreSafe {
                    if !windowOnScreenFatal {
                        placement = .visible
                        windowOnScreenFatal = true
                        if !missing.contains("quiet:window_on_screen") {
                            missing.append("quiet:window_on_screen")
                        }
                        topDetail = "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试"
                        NSRunningApplication(processIdentifier: pid)?.hide()
                        _ = terminateOwnedProcess(pid: pid, beforePIDs: beforePIDs, graceSec: 5.0, onForcedQuit: { markForcedQuit() })
                    }
                    return makeQuietCheckEntry(
                        verdict: .failed,
                        reason: "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试",
                        extra: [
                            "navigatedAway": navigatedAway,
                            "navigatedBack": navigatedBack,
                            "minimizeRestored": false,
                            "beforePng": returnBeforeURL.path,
                            "afterPng": returnAfterURL.path,
                        ]
                    )
                }
                let retAfter = captureFull()
                _ = saveImagePNG(retAfter, to: returnAfterURL)
                let restoreBlack = isImageAllBlack(cropToEditor(retAfter, scale: scale))
                if retBefore == nil || afterNavImg == nil || retAfter == nil || isImageAllBlack(cropToEditor(retBefore, scale: scale)) {
                    missing.append("quiet:capture_unavailable:return")
                    return makeQuietCheckEntry(
                        verdict: .untested,
                        reason: "截图为空或全黑，没测出往返恢复结果",
                        extra: [
                            "beforePng": returnBeforeURL.path,
                            "afterPng": returnAfterURL.path,
                        ]
                    )
                }
                if isOtherSpace && !navigatedAway && !navigatedBack && !navBlack && minOk && restoreOk && !restoreBlack {
                    return makeQuietCheckEntry(
                        verdict: .untested,
                        reason: otherSpaceNoClickReason,
                        extra: [
                            "navigatedAway": false,
                            "navigatedBack": false,
                            "minimizeRestored": true,
                            "editorAfterNavBlack": navBlack,
                            "editorAfterRestoreBlack": restoreBlack,
                            "beforePng": returnBeforeURL.path,
                            "afterPng": returnAfterURL.path,
                        ]
                    )
                }
                let ok = navigatedAway && navigatedBack && !navBlack && minOk && restoreOk && !restoreBlack
                let reason = "跳页=\(navigatedAway)/\(navigatedBack)，最小化还原=\(minOk && restoreOk)，黑屏=\(navBlack || restoreBlack)"
                return makeQuietCheckEntry(
                    verdict: ok ? .passed : .failed,
                    reason: reason,
                    extra: [
                        "navigatedAway": navigatedAway,
                        "navigatedBack": navigatedBack,
                        "minimizeRestored": minOk && restoreOk,
                        "editorAfterNavBlack": navBlack,
                        "editorAfterRestoreBlack": restoreBlack,
                        "beforePng": returnBeforeURL.path,
                        "afterPng": returnAfterURL.path,
                    ]
                )
            }),
        ],
        shouldStop: { windowOnScreenFatal || checkMidRunVisible() || checkFatalFocus() },
        stopReason: { fatalStopReason() }
    )
    for (k, v) in orderedChecks {
        checks[k] = v
    }

    // Keep combined quietClick summary in sync for backwards compatibility.
    let webBothOk = topWebClickOk && leftWebClickOk
    if webClickVerdict == .untested || editorClickVerdict == .untested {
        let combinedUntestedReason = (isOtherSpace && webClickVerdict == .untested && editorClickVerdict == .untested)
            ? otherSpaceNoClickReason
            : "网页点击=\(webClickVerdict.rawValue)，剪辑区点击=\(editorClickVerdict.rawValue)"
        checks["quietClick"] = makeQuietCheckEntry(
            verdict: .untested,
            reason: combinedUntestedReason,
            extra: [
                "webClickOk": topWebClickOk,
                "leftWebClickOk": leftWebClickOk,
                "webDeltaPt": topWebDeltaPt,
                "leftWebDeltaPt": leftWebDeltaPt,
                "beforePng": clickBeforePath,
                "afterPng": clickAfterPath,
            ]
        )
    } else {
        let edOk = (editorClickVerdict == .passed)
        let combinedOk = webBothOk && edOk
        checks["quietClick"] = makeQuietCheckEntry(
            verdict: combinedOk ? .passed : .failed,
            reason: "顶栏偏差 \(String(format: "%.2f", topWebDeltaPt)) 点、左边偏差 \(String(format: "%.2f", leftWebDeltaPt)) 点，剪辑区点选差异 \(String(format: "%.4f", editorClickDiff ?? 0.0))",
            extra: [
                "webClickOk": topWebClickOk,
                "leftWebClickOk": leftWebClickOk,
                "webDeltaPt": topWebDeltaPt,
                "leftWebDeltaPt": leftWebDeltaPt,
                "editorClickOk": edOk,
                "editorDiff": editorClickDiff ?? 0.0,
                "beforePng": clickBeforePath,
                "afterPng": clickAfterPath,
            ]
        )
    }

    // 6. quietExit (factual only — does not judge pass/fail)
    if !windowOnScreenFatal && !checkMidRunVisible() && !checkFatalFocus() {
        let exitBeforeURL = logDir.appendingPathComponent("quiet-exit-before.png")
        let exitAfterURL = logDir.appendingPathComponent("quiet-exit-after.png")
        let exitBefore = captureFull()
        _ = saveImagePNG(exitBefore, to: exitBeforeURL)
        let shutdownSent = postShutdownServer(studioURL: args.studioURL)
        usleep(1_000_000)
        let stillRunning = processIsAlive(pid)
        let exitAfter = stillRunning ? captureFull() : nil
        _ = saveImagePNG(exitAfter, to: exitAfterURL)
        let serverGoneBlack = isImageAllBlack(cropToEditor(exitAfter, scale: scale))
        let serverGoneDiff = imageDiffRatio(cropToEditor(exitBefore, scale: scale), cropToEditor(exitAfter, scale: scale))

        let closeSent = stillRunning ? pressWindowCloseButton(pid: pid) : false
        let closeStart = Date()
        var exited = !stillRunning
        if closeSent {
            let waitEnd = Date().addingTimeInterval(5.0)
            while Date() < waitEnd {
                if !processIsAlive(pid) {
                    exited = true
                    break
                }
                usleep(100_000)
            }
        }
        let exitSec = Date().timeIntervalSince(closeStart)
        checks["quietExit"] = [
            "ok": NSNull(),
            "status": "factual",
            "beforePng": exitBeforeURL.path,
            "afterPng": exitAfterURL.path,
            "serverGone": [
                "shutdownSent": shutdownSent,
                "stillRunning": stillRunning,
                "screenBlack": serverGoneBlack,
                "diffRatio": serverGoneDiff.map { $0 as Any } ?? NSNull(),
            ],
            "windowClosed": [
                "closeActionSent": closeSent,
                "exited": exited,
                "exitSeconds": round(exitSec * 100.0) / 100.0,
            ],
            "detail": "服务停后仍在运行=\(stillRunning)、黑屏=\(serverGoneBlack)；关窗后退出=\(exited)",
        ]
    }

    // 7. quietIme (fixed untested in quiet mode)
    checks["quietIme"] = makeQuietCheckEntry(
        verdict: .untested,
        reason: "要窗口在最前面才能试"
    )

    let cleanedUp = performCleanup()
    let payload = makeQuietPayload(missing: missing, checks: checks, cleanedUp: cleanedUp)
    let anyFailed = checks.values.contains { ($0 as? [String: Any])?["ok"] as? Bool == false }
    let hardMissing = missing.contains { $0 != "quiet:resize:no_size_tested" }
    if hardMissing || getFatalReason() != nil || windowOnScreenFatal {
        return (4, payload)
    }
    if anyFailed {
        return (3, payload)
    }
    if !missing.isEmpty {
        return (4, payload)
    }
    return (0, payload)
}

func runDualProbe(args: ProbeArgs, permissions: [String: Bool]) -> (Int32, [String: Any]) {
    requireNonQuiet("runDualProbe")
    let originalFrontmost = currentFrontmostApp()
    let pasteboardBefore = NSPasteboard.general.changeCount
    defer {
        restorePreviousFrontmostApp(originalFrontmost)
    }
    let logDir = resolveLogDirectory(logDir: args.logDir, outPath: args.outPath)
    guard let concatProc = launchConcat(appPath: args.appPath, projectPath: args.projectPath, studioURL: nil, logDir: logDir) else {
        return (4, ["permissions": permissions, "missing": ["concat_launch_failed"], "checks": [:]])
    }
    defer { terminateOwnProcess(concatProc) }
    let browser = NSWorkspace.shared.runningApplications.first {
        let bid = $0.bundleIdentifier ?? ""
        return bid == "com.apple.Safari" || bid == "com.google.Chrome"
    }
    let browserApp: NSRunningApplication?
    if let existing = browser {
        browserApp = existing
    } else {
        let openProc = Process()
        openProc.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        openProc.arguments = ["-a", "Safari", "about:blank"]
        try? openProc.run()
        openProc.waitUntilExit()
        usleep(1_000_000)
        browserApp = NSWorkspace.shared.runningApplications.first { $0.bundleIdentifier == "com.apple.Safari" }
    }
    guard let concatApp = NSRunningApplication(processIdentifier: concatProc.processIdentifier),
          let otherApp = browserApp,
          waitForWindow(pid: concatProc.processIdentifier) != nil else {
        return (4, ["permissions": permissions, "missing": ["dual_window_unavailable"], "checks": [:]])
    }
    var matched = 0
    for i in 0..<20 {
        let target = (i % 2 == 0) ? concatApp : otherApp
        _ = target.activate()
        usleep(180_000)
        if isPIDConfirmedFront(target.processIdentifier, snapshot: currentFrontmostSnapshot()) {
            matched += 1
        }
    }
    let ok = matched == 20
    let result: [String: Any] = [
        "permissions": permissions,
        "missing": [],
        "pasteboardUnchanged": NSPasteboard.general.changeCount == pasteboardBefore,
        "checks": [
            "dualFocus": [
                "ok": ok,
                "switches": 20,
                "matched": matched,
                "detail": "双窗焦点切换 \(matched)/20",
            ],
        ],
    ]
    return (ok ? 0 : 3, result)
}

func runEmbedProbe(args: ProbeArgs, permissions: [String: Bool], scales: [Int]) -> (Int32, [String: Any]) {
    requireNonQuiet("runEmbedProbe")
    let originalInputSourceID = currentInputSourceID()
    let originalFrontmost = currentFrontmostApp()
    let pasteboardBefore = NSPasteboard.general.changeCount
    defer {
        if let prevID = originalInputSourceID {
            _ = selectInputSource(id: prevID)
        }
        restorePreviousFrontmostApp(originalFrontmost)
    }
    let logDir = resolveLogDirectory(logDir: args.logDir, outPath: args.outPath)
    guard let concatProc = launchConcat(appPath: args.appPath, projectPath: args.projectPath, studioURL: args.studioURL, logDir: logDir) else {
        return (4, ["permissions": permissions, "missing": ["concat_launch_failed"], "checks": [:]])
    }
    defer { terminateOwnProcess(concatProc) }
    let pid = concatProc.processIdentifier
    guard var frame = waitForWindow(pid: pid) else {
        return (4, ["permissions": permissions, "missing": ["embed_window_unavailable"], "checks": [:]])
    }
    ensureOwnFrontmost(pid: pid)
    usleep(800_000)

    var checks: [String: Any] = [:]
    var missing: [String] = []
    let displayScale = scaleForFrame(frame)
    let editorMinX = frame.minX + 60.0
    let editorMinY = frame.minY + 56.0
    let editorW = max(100.0, frame.width - 60.0)
    let editorH = max(100.0, frame.height - 56.0)
    let editorX = editorMinX + editorW * 0.5
    let editorY = editorMinY + editorH * 0.35
    let inputX = frame.minX + 260.0
    let inputY = frame.minY + 28.0

    // 1. key: editor Space plays/pauses, clip Delete + Cmd+Z restores via screenshots, web input Space only types text.
    clearEvents(at: args.reportURL)
    sendClick(x: editorX, y: editorY)
    let beforePlay = captureEditorImage(pid: pid, scale: displayScale)
    sendKey(code: 49)
    usleep(350_000)
    let duringPlay = captureEditorImage(pid: pid, scale: displayScale)
    sendKey(code: 49) // pause again before undo test
    usleep(220_000)
    let playDiff = imageDiffRatio(beforePlay, duringPlay)

    var keyCaptureMissing = (playDiff == nil)
    var deleteDiff = 0.0
    var restoredDiff = 1.0
    var undoRestored = false
    let clipCandidates: [(CGFloat, CGFloat)] = [
        (editorMinX + editorW * 0.25, editorMinY + editorH * 0.80),
        (editorMinX + editorW * 0.20, editorMinY + editorH * 0.84),
        (editorMinX + editorW * 0.32, editorMinY + editorH * 0.78),
    ]
    let deleteKeyCodes: [CGKeyCode] = [51, 117] // Backspace, Forward Delete
    outerDelete: for (cx, cy) in clipCandidates {
        for keyCode in deleteKeyCodes {
            sendClick(x: cx, y: cy)
            usleep(150_000)
            let beforeDelete = captureEditorImage(pid: pid, scale: displayScale)
            sendKey(code: keyCode)
            usleep(260_000)
            let afterDelete = captureEditorImage(pid: pid, scale: displayScale)
            guard let dd = imageDiffRatio(beforeDelete, afterDelete) else {
                keyCaptureMissing = true
                break outerDelete
            }
            deleteDiff = dd
            if dd > 0.002 {
                sendKey(code: 6, flags: .maskCommand)
                usleep(300_000)
                let afterUndo = captureEditorImage(pid: pid, scale: displayScale)
                guard let rd = imageDiffRatio(beforeDelete, afterUndo),
                      let ucd = imageDiffRatio(afterDelete, afterUndo) else {
                    keyCaptureMissing = true
                    break outerDelete
                }
                restoredDiff = rd
                undoRestored = ucd > 0.002 && rd <= 0.015 && rd < dd * 0.5
                break outerDelete
            }
        }
    }

    sendClick(x: inputX, y: inputY)
    let beforeWebSpace = captureEditorImage(pid: pid, scale: displayScale)
    sendKey(code: 49)
    usleep(220_000)
    let afterWebSpace = captureEditorImage(pid: pid, scale: displayScale)
    let webSpaceDiff = imageDiffRatio(beforeWebSpace, afterWebSpace)
    if webSpaceDiff == nil {
        keyCaptureMissing = true
    }
    let keyEvents = fetchEvents(from: args.reportURL)
    let webSawSpace = keyEvents.contains { ($0["type"] as? String) == "input" && (($0["value"] as? String)?.contains(" ") == true) }
    if !keyCaptureMissing, let pd = playDiff {
        let editorPlayed = pd > 0.001
        let webOnlyTyped = webSawSpace && ((webSpaceDiff ?? 0.0) < 0.02)
        let ok = editorPlayed && undoRestored && webOnlyTyped
        checks["key"] = [
            "ok": ok,
            "editorPlayed": editorPlayed,
            "undoRestored": undoRestored,
            "webSawSpace": webSawSpace,
            "deleteDiff": deleteDiff,
            "restoredDiff": restoredDiff,
            "detail": ok ? "剪辑区空格播放、删除后 ⌘Z 恢复，网页输入框空格只打字" : "按键路由或撤销校验异常",
        ]
    } else {
        missing.append("check:key:capture_unavailable")
        checks["key"] = [
            "ok": NSNull(),
            "detail": "截图不可用，无法验证播放/撤销",
        ]
    }

    // 2. focus: alternate clicks between studio chrome and editor 20 times.
    // On the editor half, confirm both web silence AND editor Space starts then stops playback.
    var focusMatched = 0
    var webMatched = 0
    var editorMatched = 0
    var focusCaptureMissing = false
    for i in 0..<20 {
        clearEvents(at: args.reportURL)
        let toWeb = (i % 2 == 0)
        if toWeb {
            sendClick(x: inputX, y: inputY)
            sendKey(code: 0) // 'a'
            let evs = fetchEvents(from: args.reportURL)
            if evs.contains(where: { ($0["type"] as? String) == "keydown" }) {
                focusMatched += 1
                webMatched += 1
            }
        } else {
            sendClick(x: editorX, y: editorY)
            sendKey(code: 0)
            let evs = fetchEvents(from: args.reportURL)
            let webSilent = !evs.contains(where: { ($0["type"] as? String) == "keydown" })
            let fBeforePlay = captureEditorImage(pid: pid, scale: displayScale)
            sendKey(code: 49) // start playback
            usleep(300_000)
            let fDuringPlay = captureEditorImage(pid: pid, scale: displayScale)
            sendKey(code: 49) // stop playback
            usleep(220_000)
            let fAfterPause = captureEditorImage(pid: pid, scale: displayScale)
            usleep(220_000)
            let fAfterPauseSettled = captureEditorImage(pid: pid, scale: displayScale)
            guard let fPlayDiff = imageDiffRatio(fBeforePlay, fDuringPlay),
                  let fStopDiff = imageDiffRatio(fAfterPause, fAfterPauseSettled) else {
                focusCaptureMissing = true
                continue
            }
            let startedPlaying = fPlayDiff > 0.001
            let stoppedPlaying = fStopDiff <= 0.001
            if webSilent && startedPlaying && stoppedPlaying {
                focusMatched += 1
                editorMatched += 1
            }
        }
    }
    if focusCaptureMissing {
        missing.append("check:focus:capture_unavailable")
        checks["focus"] = [
            "ok": NSNull(),
            "switches": 20,
            "matched": focusMatched,
            "webMatched": webMatched,
            "editorMatched": editorMatched,
            "detail": "截图不可用，无法验证剪辑区空格启停",
        ]
    } else {
        checks["focus"] = [
            "ok": focusMatched == 20,
            "switches": 20,
            "matched": focusMatched,
            "webMatched": webMatched,
            "editorMatched": editorMatched,
            "detail": "两边焦点切换 \(focusMatched)/20（网页 \(webMatched)/10，剪辑区启停 \(editorMatched)/10）",
        ]
    }

    // 3. ime: Simplified Pinyin typing "shanlu" -> "山路" on BOTH web and editor without firing shortcuts pre-commit.
    if !selectSimplifiedPinyin() {
        missing.append("permission:pinyin")
    } else {
        // 3a. Web side
        clearEvents(at: args.reportURL)
        sendClick(x: inputX, y: inputY)
        let beforeWebIME = captureEditorImage(pid: pid, scale: displayScale)
        typeASCII("shanlu")
        usleep(150_000)
        let duringWebIME = captureEditorImage(pid: pid, scale: displayScale)
        sendKey(code: 49) // commit candidate
        usleep(200_000)
        let imeEvents = fetchEvents(from: args.reportURL)
        let webCommitted = imeEvents.contains { ($0["type"] as? String) == "input" && (($0["value"] as? String)?.contains("山路") == true) }
        let webPreDiff = imageDiffRatio(beforeWebIME, duringWebIME)
        let webNoShortcut = (webPreDiff ?? 0.0) < 0.02

        // 3b. Editor side
        var editorInput: AXUIElement? = nil
        if let winEl = windowElement(for: pid) {
            editorInput = findEditableInput(in: winEl, editorMinX: editorMinX, editorMinY: editorMinY)
            if editorInput == nil {
                editorInput = tryOpenEditorTextInput(pid: pid, windowEl: winEl, editorMinX: editorMinX, editorMinY: editorMinY)
            }
        }
        if let targetInput = editorInput {
            if let rect = axFrame(targetInput) {
                sendClick(x: rect.midX, y: rect.midY)
            }
            _ = AXUIElementSetAttributeValue(targetInput, kAXFocusedAttribute as CFString, kCFBooleanTrue)
            usleep(150_000)
            let beforeEditorIME = captureEditorImage(pid: pid, scale: displayScale)
            typeASCII("shanlu")
            usleep(150_000)
            let duringEditorIME = captureEditorImage(pid: pid, scale: displayScale)
            let editorPreDiff = imageDiffRatio(beforeEditorIME, duringEditorIME)
            sendKey(code: 49) // commit candidate
            usleep(250_000)
            let editorValue = axStringAttr(targetInput, kAXValueAttribute as CFString) ?? ""
            let editorCommitted = editorValue.contains("山路")
            sendKey(code: 53) // Escape to avoid leaving temporary edit state
            if webPreDiff == nil || editorPreDiff == nil {
                missing.append("check:ime:capture_unavailable")
                checks["ime"] = [
                    "ok": NSNull(),
                    "webCommitted": webCommitted,
                    "editorCommitted": editorCommitted,
                    "detail": "截图不可用，无法验证选字前未误触快捷键",
                ]
            } else {
                let editorNoShortcut = (editorPreDiff ?? 0.0) < 0.02
                let ok = webCommitted && webNoShortcut && editorCommitted && editorNoShortcut
                checks["ime"] = [
                    "ok": ok,
                    "webCommitted": webCommitted,
                    "editorCommitted": editorCommitted,
                    "noShortcut": webNoShortcut && editorNoShortcut,
                    "detail": ok ? "网页端与剪辑区简体拼音输入「山路」均未误触快捷键" : "中文输入或选字前快捷键异常",
                ]
            }
        } else {
            missing.append("check:ime:editor_input")
            checks["ime"] = [
                "ok": NSNull(),
                "webCommitted": webCommitted,
                "detail": "网页端拼音已测，但剪辑区找不到可输入文字的位置",
            ]
        }
    }

    // 4. resize: test every display scale present on this Mac (1x / 2x); skip absent scales.
    let sizes: [(CGFloat, CGFloat)] = [(1280, 720), (1440, 900), (1600, 1000)]
    var maxDelta = 0.0
    var testedCount = 0
    var attemptedCount = 0
    var resizeOk = true
    var testedScales: Set<Int> = []
    for screen in NSScreen.screens {
        let scale = max(1, Int(round(screen.backingScaleFactor)))
        let visible = screen.visibleFrame
        for (w, h) in sizes {
            ensureOwnFrontmost(pid: pid)
            let origin = CGPoint(x: visible.minX + 20, y: 80)
            attemptedCount += 1
            testedScales.insert(scale)
            guard setWindowFrame(pid: pid, origin: origin, size: CGSize(width: w, height: h)),
                  let actual = windowFrame(for: pid) else {
                resizeOk = false
                continue
            }
            frame = actual
            clearEvents(at: args.reportURL)
            let expectedX: CGFloat = 100.0
            let expectedY: CGFloat = 28.0
            sendClick(x: actual.minX + expectedX, y: actual.minY + expectedY)
            let evs = fetchEvents(from: args.reportURL)
            if let hit = evs.first(where: { ($0["type"] as? String) == "click" }),
               let cx = hit["clientX"] as? Double,
               let cy = hit["clientY"] as? Double {
                let delta = hypot(cx - Double(expectedX), cy - Double(expectedY))
                maxDelta = max(maxDelta, delta)
                testedCount += 1
                if delta > 2.0 {
                    resizeOk = false
                }
            } else {
                resizeOk = false
            }
        }
    }
    var skippedScales: [String] = []
    var skippedNotes: [String] = []
    if !scales.contains(1) {
        skippedScales.append("1x")
        skippedNotes.append("没有 1 倍屏，没测")
    }
    if !scales.contains(2) {
        skippedScales.append("2x")
        skippedNotes.append("没有 2 倍屏，没测")
    }
    if testedScales.isEmpty || attemptedCount == 0 {
        missing.append("check:resize:no_display_tested")
        checks["resize"] = [
            "ok": NSNull(),
            "maxDeltaPt": maxDelta,
            "testedCount": testedCount,
            "sizes": sizes.map { [Int($0.0), Int($0.1)] },
            "scales": [],
            "skipped": skippedScales,
            "detail": "没有测到任何屏幕",
        ]
    } else {
        let baseDetail = "三种窗口尺寸最大点击偏差 \(String(format: "%.2f", maxDelta)) 点（上限 2.0 点）"
        let detail = skippedNotes.isEmpty ? baseDetail : "\(baseDetail)；\(skippedNotes.joined(separator: "；"))"
        checks["resize"] = [
            "ok": resizeOk && testedCount > 0 && maxDelta <= 2.0,
            "maxDeltaPt": maxDelta,
            "testedCount": testedCount,
            "sizes": sizes.map { [Int($0.0), Int($0.1)] },
            "scales": Array(testedScales).sorted(),
            "skipped": skippedScales,
            "detail": detail,
        ]
    }

    // 5. appFocusLoss: switch to another app and back 5 times; must stay alive with visible editor.
    let flAfterURL = logDir.appendingPathComponent("app-focus-loss-after.png")
    let concatApp = NSRunningApplication(processIdentifier: pid)
    let otherApp: NSRunningApplication? = {
        if let orig = originalFrontmost, orig.processIdentifier != pid, !orig.isTerminated {
            return orig
        }
        return NSWorkspace.shared.runningApplications.first {
            $0.activationPolicy == .regular && $0.processIdentifier != pid && !$0.isTerminated
        }
    }()
    if let targetConcat = concatApp, let targetOther = otherApp {
        var switchedAway = 0
        var switchedBack = 0
        var visibleRounds = 0
        var crashed = false
        var crashDetail: String? = nil
        var captureMissing = false
        var lastImg: CGImage? = nil
        for _ in 0..<5 {
            _ = targetOther.activate()
            usleep(350_000)
            if isPIDConfirmedFront(targetOther.processIdentifier, snapshot: currentFrontmostSnapshot()) {
                switchedAway += 1
            }
            if ownedProcessExited(pid) {
                usleep(100_000)
                crashed = true
                crashDetail = readFatalCrashLine(logDir: logDir)
                break
            }
            _ = targetConcat.activate()
            usleep(400_000)
            if isPIDConfirmedFront(pid, snapshot: currentFrontmostSnapshot()) {
                switchedBack += 1
            }
            if ownedProcessExited(pid) {
                usleep(100_000)
                crashed = true
                crashDetail = readFatalCrashLine(logDir: logDir)
                break
            }
            let edImg = captureEditorImage(pid: pid, scale: displayScale)
            lastImg = edImg
            if edImg == nil {
                captureMissing = true
            } else if !isImageAllBlack(edImg) {
                visibleRounds += 1
            }
        }
        _ = saveImagePNG(lastImg, to: flAfterURL)
        if crashed {
            var entry: [String: Any] = [
                "ok": false,
                "rounds": 5,
                "switchedAway": switchedAway,
                "switchedBack": switchedBack,
                "visibleRounds": visibleRounds,
                "crashed": true,
                "afterPng": flAfterURL.path,
                "detail": crashDetail ?? "切到别的程序再切回来时崩溃",
            ]
            if let c = crashDetail {
                entry["crash"] = c
            }
            checks["appFocusLoss"] = entry
        } else if captureMissing {
            missing.append("check:appFocusLoss:capture_unavailable")
            checks["appFocusLoss"] = [
                "ok": NSNull(),
                "status": "untested",
                "rounds": 5,
                "switchedAway": switchedAway,
                "switchedBack": switchedBack,
                "visibleRounds": visibleRounds,
                "crashed": false,
                "afterPng": flAfterURL.path,
                "detail": "截图不可用，无法验证切回后画面",
            ]
        } else {
            let ok = switchedAway == 5 && switchedBack == 5 && visibleRounds == 5
            checks["appFocusLoss"] = [
                "ok": ok,
                "rounds": 5,
                "switchedAway": switchedAway,
                "switchedBack": switchedBack,
                "visibleRounds": visibleRounds,
                "crashed": false,
                "afterPng": flAfterURL.path,
                "detail": "切到别的程序再切回来 \(switchedBack)/5 次，未崩=true，画面正常=\(visibleRounds)/5",
            ]
        }
    } else {
        missing.append("check:appFocusLoss:no_other_app")
        checks["appFocusLoss"] = [
            "ok": NSNull(),
            "status": "untested",
            "rounds": 5,
            "detail": "找不到可切换的其它程序，没测",
        ]
    }

    let payload: [String: Any] = [
        "permissions": permissions,
        "missing": missing,
        "pasteboardUnchanged": NSPasteboard.general.changeCount == pasteboardBefore,
        "checks": checks,
    ]
    if !missing.isEmpty {
        return (4, payload)
    }
    let anyFailed = checks.values.contains { ($0 as? [String: Any])?["ok"] as? Bool == false }
    return (anyFailed ? 3 : 0, payload)
}

func emitPayload(_ payload: [String: Any], outPath: String) {
    if !outPath.isEmpty {
        try? writeJSONAtomic(payload, to: outPath)
    } else if let data = try? JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys]),
              let text = String(data: data, encoding: .utf8) {
        print(text)
    }
}

let args = parseArgs(CommandLine.arguments)
if args.selftest {
    let (code, payload) = runSelfTest()
    emitPayload(payload, outPath: args.outPath)
    exit(code)
}
if args.checkIdle {
    let verdict = readUserIdleVerdict()
    let payload: [String: Any] = [
        "idle": verdict.isIdle,
        "secondsSinceLastInput": verdict.secondsSinceLastInput.map { $0 as Any } ?? NSNull(),
        "detail": verdict.detail,
        "missing": verdict.isIdle ? [] : ["quiet:user_active"],
    ]
    emitPayload(payload, outPath: args.outPath)
    exit(verdict.isIdle ? 0 : 4)
}
if args.mode == "quiet" {
    isQuietMode = true
}

// Keep NSApplication connected to WindowServer (prohibited: no Dock icon, no focus steal)
// and pump RunLoop.main on the main thread so NSWorkspace.shared.frontmostApplication stays fresh.
let nsApp = NSApplication.shared
nsApp.setActivationPolicy(.prohibited)

var probeFinished = false
var finalExitCode: Int32 = 4
let keepAlive = Port()
RunLoop.main.add(keepAlive, forMode: .default)

let worker = DispatchQueue(label: "concat.probe.worker", qos: .userInitiated)
worker.async {
    let (permissions, missing, scales) = checkPrerequisites()
    let payload: [String: Any]
    let exitCode: Int32

    if args.checkPrereqs {
        payload = [
            "permissions": permissions,
            "missing": missing,
            "scales": scales,
        ]
        exitCode = missing.isEmpty ? 0 : 4
    } else if args.mode == "quiet" {
        let quietMissing = missing.filter { $0 != "permission:pinyin" }
        if !quietMissing.isEmpty {
            payload = [
                "quietMode": true,
                "permissions": permissions,
                "missing": quietMissing,
                "scales": scales,
                "checks": [:],
            ]
            exitCode = 4
        } else {
            (exitCode, payload) = runQuietProbe(args: args, permissions: permissions)
        }
    } else if !missing.isEmpty {
        payload = [
            "permissions": permissions,
            "missing": missing,
            "scales": scales,
            "checks": [:],
        ]
        exitCode = 4
    } else if args.mode == "dual" {
        (exitCode, payload) = runDualProbe(args: args, permissions: permissions)
    } else {
        (exitCode, payload) = runEmbedProbe(args: args, permissions: permissions, scales: scales)
    }

    emitPayload(payload, outPath: args.outPath)
    DispatchQueue.main.async {
        finalExitCode = exitCode
        probeFinished = true
    }
}

while !probeFinished {
    RunLoop.main.run(mode: .default, before: Date(timeIntervalSinceNow: 0.1))
}
exit(finalExitCode)
