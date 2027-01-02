import AppKit
import CoreLocation
import Darwin
import Foundation
import Photos

@_silgen_name("flock")
private func posixFlock(_ fd: Int32, _ operation: Int32) -> Int32

// PhotoKit helper for exporting album assets, generating 1080px previews,
// creating/adding to the two allowed triage albums ("特别好", "建议删"),
// and importing a single finalized video file into the Photos library.
// PeopleAlbum.swift separately handles membership in managed people albums.
// Neither mode deletes or edits photos.

private let defaultFloorBytes: Int64 = 8 * 1024 * 1024 * 1024
private let authPromptTimeoutSeconds: TimeInterval = 120.0
private let resourceIdleTimeoutSeconds: TimeInterval = 180.0
private let previewMaxLongEdge: Int = 1080
private let allowedWriteAlbums: Set<String> = ["特别好", "建议删"]

private struct SimpleError: Error {
    let message: String
}

private enum TransferOutcome: Equatable {
    case succeeded
    case failed(code: String, message: String)
}

/// Photos-independent single-registration termination gate using a monotonic clock.
/// Only the first registered outcome wins; later completions or errors cannot overwrite it.
private final class TransferTerminationGate: @unchecked Sendable {
    private let lock = NSLock()
    private var outcome: TransferOutcome?
    private var lastActivityNanos: UInt64 = DispatchTime.now().uptimeNanoseconds

    func touchActivity(nowNanos: UInt64 = DispatchTime.now().uptimeNanoseconds) {
        lock.lock()
        lastActivityNanos = nowNanos
        lock.unlock()
    }

    func idleSeconds(nowNanos: UInt64 = DispatchTime.now().uptimeNanoseconds) -> Double {
        lock.lock()
        let last = lastActivityNanos
        lock.unlock()
        guard nowNanos >= last else { return 0.0 }
        return Double(nowNanos - last) / 1_000_000_000.0
    }

    func register(_ candidate: TransferOutcome) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard outcome == nil else { return false }
        outcome = candidate
        return true
    }

    func currentOutcome() -> TransferOutcome? {
        lock.lock()
        defer { lock.unlock() }
        return outcome
    }

    var isTerminated: Bool {
        return currentOutcome() != nil
    }
}

private final class LockedRequestID: @unchecked Sendable {
    private let lock = NSLock()
    private var value: PHAssetResourceDataRequestID = PHInvalidAssetResourceDataRequestID

    func set(_ id: PHAssetResourceDataRequestID) {
        lock.lock()
        value = id
        lock.unlock()
    }

    func get() -> PHAssetResourceDataRequestID {
        lock.lock()
        defer { lock.unlock() }
        return value
    }
}

private final class LockedImageRequestID: @unchecked Sendable {
    private let lock = NSLock()
    private var value: PHImageRequestID = PHInvalidImageRequestID

    func set(_ id: PHImageRequestID) {
        lock.lock()
        value = id
        lock.unlock()
    }

    func get() -> PHImageRequestID {
        lock.lock()
        defer { lock.unlock() }
        return value
    }
}

private func isNoSpaceError(_ error: Error) -> Bool {
    var current: NSError? = error as NSError
    var depth = 0
    while let ns = current, depth < 8 {
        if ns.domain == NSPOSIXErrorDomain && ns.code == Int(ENOSPC) {
            return true
        }
        if ns.domain == NSCocoaErrorDomain && ns.code == NSFileWriteOutOfSpaceError {
            return true
        }
        current = ns.userInfo[NSUnderlyingErrorKey] as? NSError
        depth += 1
    }
    return false
}

private struct CLIOptions {
    var mode: String = ""
    var album: String = ""
    var resultPath: String = ""
    var destPath: String = ""
    var appLockPath = ""
    var deadline: TimeInterval?
    var idsFilePath: String = ""
    var since: String = ""
    var until: String = ""
    var limit: Int = 200
    var excludeAlbumsFilePath: String = ""
    var excludeIDsFilePath: String = ""
    var floorBytes: Int64 = defaultFloorBytes
    var prompt: Bool = false
    var videoPath: String = ""
    var assetID: String = ""
    var expectedFilename: String = ""
    var expectedSize: Int64?
}

private func parseArguments(_ argv: [String]) -> Result<CLIOptions, SimpleError> {
    var opts = CLIOptions()
    var i = 1
    while i < argv.count {
        let arg = argv[i]
        if arg.hasPrefix("-psn_") || arg == "-NSDocumentRevisionsDebugMode" {
            i += 1
            if arg == "-NSDocumentRevisionsDebugMode" && i < argv.count && !argv[i].hasPrefix("-") {
                i += 1
            }
            continue
        }
        switch arg {
        case "--mode":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing value for --mode")) }
            opts.mode = argv[i + 1]
            i += 2
        case "--album":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing value for --album")) }
            opts.album = argv[i + 1]
            i += 2
        case "--result":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing value for --result")) }
            opts.resultPath = argv[i + 1]
            i += 2
        case "--deadline":
            guard i + 1 < argv.count, let value = TimeInterval(argv[i + 1]), value.isFinite else {
                return .failure(SimpleError(message: "invalid --deadline"))
            }
            opts.deadline = value
            i += 2
        case "--app-lock":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing --app-lock")) }
            opts.appLockPath = argv[i + 1]
            i += 2
        case "--dest":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing value for --dest")) }
            opts.destPath = argv[i + 1]
            i += 2
        case "--ids-file":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing value for --ids-file")) }
            opts.idsFilePath = argv[i + 1]
            i += 2
        case "--since":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing value for --since")) }
            opts.since = argv[i + 1]
            i += 2
        case "--until":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing value for --until")) }
            opts.until = argv[i + 1]
            i += 2
        case "--limit":
            guard i + 1 < argv.count, let parsed = Int(argv[i + 1]), parsed > 0 else {
                return .failure(SimpleError(message: "invalid value for --limit"))
            }
            opts.limit = parsed
            i += 2
        case "--exclude-albums-file":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing value for --exclude-albums-file")) }
            opts.excludeAlbumsFilePath = argv[i + 1]
            i += 2
        case "--exclude-ids-file":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing value for --exclude-ids-file")) }
            opts.excludeIDsFilePath = argv[i + 1]
            i += 2
        case "--floor-bytes":
            guard i + 1 < argv.count, let parsed = Int64(argv[i + 1]), parsed >= 0 else {
                return .failure(SimpleError(message: "invalid value for --floor-bytes"))
            }
            opts.floorBytes = parsed
            i += 2
        case "--video":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing value for --video")) }
            opts.videoPath = argv[i + 1]
            i += 2
        case "--asset-id":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing value for --asset-id")) }
            opts.assetID = argv[i + 1]
            i += 2
        case "--expected-filename":
            guard i + 1 < argv.count else { return .failure(SimpleError(message: "missing value for --expected-filename")) }
            opts.expectedFilename = argv[i + 1]
            i += 2
        case "--expected-size":
            guard i + 1 < argv.count, let parsed = Int64(argv[i + 1]), parsed > 0 else {
                return .failure(SimpleError(message: "invalid value for --expected-size"))
            }
            opts.expectedSize = parsed
            i += 2
        case "--prompt":
            opts.prompt = true
            i += 1
        default:
            return .failure(SimpleError(message: "unknown argument: \(arg)"))
        }
    }
    if opts.resultPath.isEmpty {
        return .failure(SimpleError(message: "missing required --result"))
    }
    if !["status", "list", "export", "preview", "album-add", "film-import", "film-check", "people-album"].contains(opts.mode) {
        return .failure(SimpleError(message: "invalid or missing --mode: \(opts.mode)"))
    }
    return .success(opts)
}

private func writeJSONAtomic(_ payload: [String: Any], to path: String) -> (ok: Bool, noSpace: Bool) {
    let targetURL = URL(fileURLWithPath: path)
    do {
        let data = try JSONSerialization.data(
            withJSONObject: payload,
            options: [.prettyPrinted, .sortedKeys]
        )
        try data.write(to: targetURL, options: .atomic)
        return (true, false)
    } catch {
        return (false, isNoSpaceError(error))
    }
}

private func authorizationString(_ status: PHAuthorizationStatus) -> String {
    switch status {
    case .notDetermined:
        return "not_determined"
    case .denied:
        return "denied"
    case .restricted:
        return "restricted"
    case .limited:
        return "limited"
    case .authorized:
        return "authorized"
    @unknown default:
        return "unknown"
    }
}

private final class AuthPromptState: @unchecked Sendable {
    private let lock = NSLock()
    private var completedStatus: PHAuthorizationStatus?

    func complete(with status: PHAuthorizationStatus) {
        lock.lock()
        completedStatus = status
        lock.unlock()
    }

    func value() -> PHAuthorizationStatus? {
        lock.lock()
        defer { lock.unlock() }
        return completedStatus
    }
}

private func resolveAuthorization(prompt: Bool) -> (status: PHAuthorizationStatus, timedOut: Bool) {
    let current = PHPhotoLibrary.authorizationStatus(for: .readWrite)
    guard prompt && current == .notDetermined else {
        return (current, false)
    }

    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)

    let state = AuthPromptState()
    PHPhotoLibrary.requestAuthorization(for: .readWrite) { newStatus in
        state.complete(with: newStatus)
    }

    let startNanos = DispatchTime.now().uptimeNanoseconds
    let limitNanos = UInt64(authPromptTimeoutSeconds * 1_000_000_000.0)
    while DispatchTime.now().uptimeNanoseconds - startNanos < limitNanos {
        if let resolved = state.value() {
            return (resolved, false)
        }
        RunLoop.main.run(mode: .default, before: Date().addingTimeInterval(0.05))
    }
    if let resolved = state.value() {
        return (resolved, false)
    }
    return (.notDetermined, true)
}

private func iso8601String(_ date: Date?) -> Any {
    guard let date = date else { return NSNull() }
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return formatter.string(from: date)
}

private func parseISO8601Date(_ raw: String) -> Date? {
    let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !trimmed.isEmpty else { return nil }
    let withFrac = ISO8601DateFormatter()
    withFrac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let d = withFrac.date(from: trimmed) {
        return d
    }
    let plain = ISO8601DateFormatter()
    plain.formatOptions = [.withInternetDateTime]
    if let d = plain.date(from: trimmed) {
        return d
    }
    let dateOnly = ISO8601DateFormatter()
    dateOnly.formatOptions = [.withFullDate]
    return dateOnly.date(from: trimmed)
}

private func modificationDatesMatch(expected: String?, actual: Date?) -> Bool {
    switch (expected, actual) {
    case (nil, nil):
        return true
    case (nil, _?), (_?, nil):
        return false
    case let (expStr?, actDate?):
        if let actualStr = iso8601String(actDate) as? String, actualStr == expStr {
            return true
        }
        if let expDate = parseISO8601Date(expStr) {
            return abs(expDate.timeIntervalSince(actDate)) < 0.001
        }
        return false
    }
}

private func mediaTypeString(_ mediaType: PHAssetMediaType) -> String {
    switch mediaType {
    case .image:
        return "image"
    case .video:
        return "video"
    case .audio:
        return "audio"
    case .unknown:
        return "unknown"
    @unknown default:
        return "unknown"
    }
}

private func resourceTypeString(_ type: PHAssetResourceType) -> String {
    switch type {
    case .photo:
        return "photo"
    case .video:
        return "video"
    case .audio:
        return "audio"
    case .alternatePhoto:
        return "alternatePhoto"
    case .fullSizePhoto:
        return "fullSizePhoto"
    case .fullSizeVideo:
        return "fullSizeVideo"
    case .adjustmentData:
        return "adjustmentData"
    case .adjustmentBasePhoto:
        return "adjustmentBasePhoto"
    case .pairedVideo:
        return "pairedVideo"
    case .fullSizePairedVideo:
        return "fullSizePairedVideo"
    case .adjustmentBasePairedVideo:
        return "adjustmentBasePairedVideo"
    case .adjustmentBaseVideo:
        return "adjustmentBaseVideo"
    case .photoProxy:
        return "photoProxy"
    @unknown default:
        return "other_\(type.rawValue)"
    }
}

private let exportableResourceTypes: Set<PHAssetResourceType> = [
    .photo,
    .video,
    .pairedVideo,
    .fullSizePhoto,
    .fullSizeVideo,
    .fullSizePairedVideo,
]

private func resourceFileSize(_ resource: PHAssetResource) -> Int64? {
    let selector = NSSelectorFromString("fileSize")
    guard resource.responds(to: selector) else { return nil }
    return (resource.value(forKey: "fileSize") as? NSNumber)?.int64Value
}

private enum AlbumLookupResult {
    case found(PHAssetCollection)
    case notFound
    case ambiguous(Int)
}

private func lookupUserAlbum(named albumName: String) -> AlbumLookupResult {
    let collections = PHAssetCollection.fetchAssetCollections(
        with: .album,
        subtype: .albumRegular,
        options: nil
    )
    var matches: [PHAssetCollection] = []
    collections.enumerateObjects { collection, _, _ in
        if collection.localizedTitle == albumName {
            matches.append(collection)
        }
    }
    if matches.isEmpty {
        return .notFound
    }
    if matches.count > 1 {
        return .ambiguous(matches.count)
    }
    return .found(matches[0])
}

private func availableCapacityBytes(at directoryURL: URL) -> Int64? {
    do {
        let values = try directoryURL.resourceValues(forKeys: [.volumeAvailableCapacityKey])
        guard let capacity = values.volumeAvailableCapacity else {
            return nil
        }
        return Int64(capacity)
    } catch {
        return nil
    }
}

private func handleStatus(_ opts: CLIOptions) -> [String: Any] {
    let (status, timedOut) = resolveAuthorization(prompt: opts.prompt)
    let authStr = authorizationString(status)
    if timedOut {
        return [
            "ok": false,
            "mode": "status",
            "code": "auth_timeout",
            "authorization": authStr,
            "album": opts.album,
            "album_found": NSNull(),
            "album_count": NSNull(),
            "asset_count": NSNull(),
            "message": "等待照片授权超时。",
        ]
    }

    var albumFound: Any = NSNull()
    var albumCount: Any = NSNull()
    var assetCount: Any = NSNull()
    var code = "ok"

    if status == .authorized || status == .limited {
        if !opts.album.isEmpty {
            switch lookupUserAlbum(named: opts.album) {
            case .found(let collection):
                albumFound = true
                albumCount = 1
                let assets = PHAsset.fetchAssets(in: collection, options: nil)
                assetCount = assets.count
            case .notFound:
                albumFound = false
                albumCount = 0
                assetCount = 0
            case .ambiguous(let count):
                albumFound = false
                albumCount = count
                assetCount = NSNull()
            }
        }
        if status == .limited {
            code = "auth_limited"
        }
    } else {
        code = "auth_\(authStr)"
    }

    return [
        "ok": status == .authorized,
        "mode": "status",
        "code": code,
        "authorization": authStr,
        "limited": status == .limited,
        "album": opts.album,
        "album_found": albumFound,
        "album_count": albumCount,
        "asset_count": assetCount,
    ]
}

private func handleList(_ opts: CLIOptions) -> [String: Any] {
    let (status, timedOut) = resolveAuthorization(prompt: opts.prompt)
    let authStr = authorizationString(status)
    if timedOut {
        return [
            "ok": false,
            "mode": "list",
            "code": "auth_timeout",
            "authorization": authStr,
            "album": opts.album,
            "message": "等待照片授权超时。",
        ]
    }
    guard status == .authorized || status == .limited else {
        return [
            "ok": false,
            "mode": "list",
            "code": "auth_\(authStr)",
            "authorization": authStr,
            "album": opts.album,
            "message": "未获得照片库访问权限。",
        ]
    }
    guard !opts.album.isEmpty else {
        return [
            "ok": false,
            "mode": "list",
            "code": "invalid_argument",
            "authorization": authStr,
            "message": "缺少相册名称。",
        ]
    }

    switch lookupUserAlbum(named: opts.album) {
    case .notFound:
        return [
            "ok": false,
            "mode": "list",
            "code": "album_not_found",
            "authorization": authStr,
            "limited": status == .limited,
            "album": opts.album,
            "album_count": 0,
            "message": "找不到相册。",
        ]
    case .ambiguous(let count):
        return [
            "ok": false,
            "mode": "list",
            "code": "album_ambiguous",
            "authorization": authStr,
            "limited": status == .limited,
            "album": opts.album,
            "album_count": count,
            "message": "存在多个同名相册。",
        ]
    case .found(let collection):
        let fetchedAssets = PHAsset.fetchAssets(in: collection, options: nil)
        var assets: [PHAsset] = []
        assets.reserveCapacity(fetchedAssets.count)
        fetchedAssets.enumerateObjects { asset, _, _ in
            assets.append(asset)
        }
        assets.sort { lhs, rhs in
            switch (lhs.creationDate, rhs.creationDate) {
            case let (l?, r?) where l != r:
                return l < r
            case (_?, nil):
                return true
            case (nil, _?):
                return false
            default:
                return lhs.localIdentifier < rhs.localIdentifier
            }
        }

        var rows: [[String: Any]] = []
        rows.reserveCapacity(assets.count)
        for asset in assets {
            let resources = PHAssetResource.assetResources(for: asset).map { resource -> [String: Any] in
                let sizeVal: Any = resourceFileSize(resource) ?? NSNull()
                return [
                    "type": resourceTypeString(resource.type),
                    "originalFilename": resource.originalFilename,
                    "uniformTypeIdentifier": resource.uniformTypeIdentifier,
                    "fileSize": sizeVal,
                ]
            }
            rows.append([
                "localIdentifier": asset.localIdentifier,
                "creationDate": iso8601String(asset.creationDate),
                "modificationDate": iso8601String(asset.modificationDate),
                "mediaType": mediaTypeString(asset.mediaType),
                "isLivePhoto": asset.mediaSubtypes.contains(.photoLive),
                "resources": resources,
            ])
        }

        return [
            "ok": true,
            "mode": "list",
            "code": status == .limited ? "auth_limited" : "ok",
            "authorization": authStr,
            "limited": status == .limited,
            "album": opts.album,
            "album_count": 1,
            "assets": rows,
        ]
    }
}

private struct ExportedResourceResult {
    var ok: Bool
    var code: String
    var message: String
    var stagedFilename: String?
    var bytesWritten: Int64
    var fileSize: Int64?
}

private final class ByteCounter: @unchecked Sendable {
    private let lock = NSLock()
    private var total: Int64 = 0

    func add(_ delta: Int64) {
        lock.lock()
        total += delta
        lock.unlock()
    }

    var value: Int64 {
        lock.lock()
        defer { lock.unlock() }
        return total
    }
}

// Both URLs are in the private run directory created by Python.
private func finishStagedFile(
    _ handle: FileHandle, from part: URL, to final: URL,
    floorBytes: Int64, gate: TransferTerminationGate
) -> TransferOutcome {
    if Darwin.fsync(handle.fileDescriptor) != 0 {
        let code = errno == ENOSPC ? "no_space" : "write_failed"
        try? handle.close()
        return .failed(code: code, message: "同步暂存文件失败。")
    }
    do {
        try handle.close()
    } catch {
        return .failed(code: isNoSpaceError(error) ? "no_space" : "write_failed", message: "关闭暂存文件失败。")
    }
    guard let available = availableCapacityBytes(at: final.deletingLastPathComponent()) else {
        return .failed(code: "space_unreadable", message: "无法读取目标卷可用空间。")
    }
    guard available >= floorBytes else {
        return .failed(code: "no_space", message: "写入后剩余空间低于底线。")
    }
    if let stopped = gate.currentOutcome() { return stopped }
    guard Darwin.rename(part.path, final.path) == 0 else {
        return .failed(code: errno == ENOSPC ? "no_space" : "write_failed", message: "暂存文件改名失败。")
    }
    return .succeeded
}

private func exportSingleResource(
    _ resource: PHAssetResource,
    destURL: URL,
    stagedFilename: String,
    floorBytes: Int64
) -> ExportedResourceResult {
    let expectedSize = resourceFileSize(resource)
    guard let initialAvail = availableCapacityBytes(at: destURL) else {
        return ExportedResourceResult(
            ok: false,
            code: "space_unreadable",
            message: "无法读取目标卷可用空间。",
            stagedFilename: nil,
            bytesWritten: 0,
            fileSize: expectedSize
        )
    }
    if initialAvail < floorBytes || (expectedSize != nil && initialAvail - expectedSize! < floorBytes) {
        return ExportedResourceResult(
            ok: false,
            code: "no_space",
            message: "磁盘可用空间低于底线，停止导出。",
            stagedFilename: nil,
            bytesWritten: 0,
            fileSize: expectedSize
        )
    }

    let finalURL = destURL.appendingPathComponent(stagedFilename)
    let partURL = destURL.appendingPathComponent(stagedFilename + ".part")

    // Refuse if staging target or .part already exists; never delete pre-existing files.
    if FileManager.default.fileExists(atPath: finalURL.path) || FileManager.default.fileExists(atPath: partURL.path) {
        return ExportedResourceResult(
            ok: false,
            code: "dest_exists",
            message: "暂存目标文件已存在，拒绝覆盖。",
            stagedFilename: nil,
            bytesWritten: 0,
            fileSize: expectedSize
        )
    }

    let partFD = Darwin.open(partURL.path, O_CREAT | O_EXCL | O_WRONLY, 0o600)
    if partFD < 0 {
        let err = errno
        if err == EEXIST {
            return ExportedResourceResult(
                ok: false,
                code: "dest_exists",
                message: "暂存临时文件已存在，拒绝覆盖。",
                stagedFilename: nil,
                bytesWritten: 0,
                fileSize: expectedSize
            )
        }
        if err == ENOSPC {
            return ExportedResourceResult(
                ok: false,
                code: "no_space",
                message: "创建临时文件时磁盘已满。",
                stagedFilename: nil,
                bytesWritten: 0,
                fileSize: expectedSize
            )
        }
        return ExportedResourceResult(
            ok: false,
            code: "write_failed",
            message: "无法创建临时导出文件（errno=\(err)）。",
            stagedFilename: nil,
            bytesWritten: 0,
            fileSize: expectedSize
        )
    }

    let handle = FileHandle(fileDescriptor: partFD, closeOnDealloc: false)
    let writtenBytes = ByteCounter()
    let ioQueue = DispatchQueue(label: "local.production-desk.photos-album-export.io")
    let notifyQueue = DispatchQueue(label: "local.production-desk.photos-album-export.notify")
    let gate = TransferTerminationGate()
    let reqIDBox = LockedRequestID()
    let semaphore = DispatchSemaphore(value: 0)
    let manager = PHAssetResourceManager.default()
    let requestOptions = PHAssetResourceRequestOptions()
    requestOptions.isNetworkAccessAllowed = true

    func cancelActiveRequest() {
        let id = reqIDBox.get()
        if id != PHInvalidAssetResourceDataRequestID {
            manager.cancelDataRequest(id)
        }
    }

    func triggerTermination(_ outcome: TransferOutcome, shouldCancel: Bool) {
        guard gate.register(outcome) else { return }
        notifyQueue.async { semaphore.signal() }
        if case .failed = outcome {
            ioQueue.async {
                try? handle.close()
                try? FileManager.default.removeItem(at: partURL)
            }
        }
        if shouldCancel { cancelActiveRequest() }
    }

    let watchdogQueue = DispatchQueue(label: "local.production-desk.photos-album-export.watchdog")
    let watchdog = DispatchSource.makeTimerSource(queue: watchdogQueue)
    watchdog.schedule(deadline: .now() + 1.0, repeating: 1.0)
    watchdog.setEventHandler {
        if !gate.isTerminated && gate.idleSeconds() >= resourceIdleTimeoutSeconds {
            triggerTermination(
                .failed(code: "timeout", message: "单个资源超过 180 秒无新数据，已取消。"),
                shouldCancel: true
            )
        }
    }
    watchdog.resume()

    let reqID = manager.requestData(
        for: resource,
        options: requestOptions,
        dataReceivedHandler: { chunk in
            ioQueue.sync {
                autoreleasepool {
                    if gate.isTerminated {
                        return
                    }
                    gate.touchActivity()

                    guard let availBefore = availableCapacityBytes(at: destURL) else {
                        triggerTermination(
                            .failed(code: "space_unreadable", message: "写入前无法读取可用空间。"),
                            shouldCancel: true
                        )
                        return
                    }
                    if availBefore - Int64(chunk.count) < floorBytes {
                        triggerTermination(
                            .failed(code: "no_space", message: "写入前剩余空间低于底线，已取消。"),
                            shouldCancel: true
                        )
                        return
                    }

                    do {
                        try handle.write(contentsOf: chunk)
                        writtenBytes.add(Int64(chunk.count))
                        gate.touchActivity()
                    } catch {
                        let code = isNoSpaceError(error) ? "no_space" : "write_failed"
                        triggerTermination(
                            .failed(code: code, message: "写入临时文件失败：\(error.localizedDescription)"),
                            shouldCancel: true
                        )
                        return
                    }

                    guard let availAfter = availableCapacityBytes(at: destURL) else {
                        triggerTermination(
                            .failed(code: "space_unreadable", message: "写入后无法读取可用空间。"),
                            shouldCancel: true
                        )
                        return
                    }
                    if availAfter < floorBytes {
                        triggerTermination(
                            .failed(code: "no_space", message: "写入后剩余空间低于底线，已取消。"),
                            shouldCancel: true
                        )
                    }
                }
            }
        },
        completionHandler: { error in
            if let error = error {
                let code = isNoSpaceError(error) ? "no_space" : "export_failed"
                triggerTermination(
                    .failed(code: code, message: error.localizedDescription),
                    shouldCancel: false
                )
            } else {
                ioQueue.async {
                    guard !gate.isTerminated else { return }
                    let outcome = finishStagedFile(handle, from: partURL, to: finalURL, floorBytes: floorBytes, gate: gate)
                    triggerTermination(outcome, shouldCancel: false)
                }
            }
        }
    )

    reqIDBox.set(reqID)
    if case .failed = gate.currentOutcome(), reqID != PHInvalidAssetResourceDataRequestID {
        manager.cancelDataRequest(reqID)
    }

    semaphore.wait()
    watchdog.cancel()

    let written = writtenBytes.value
    if case let .failed(errCode, errMsg) = gate.currentOutcome() {
        return ExportedResourceResult(
            ok: false,
            code: errCode,
            message: errMsg,
            stagedFilename: nil,
            bytesWritten: written,
            fileSize: expectedSize
        )
    }

    return ExportedResourceResult(
        ok: true,
        code: "ok",
        message: "ok",
        stagedFilename: stagedFilename,
        bytesWritten: written,
        fileSize: expectedSize
    )
}

private struct CodedError: Error {
    let code: String
    let message: String
}

private func acquireFileLock(at lockPath: String) -> Result<Int32, CodedError> {
    let lockFD = Darwin.open(lockPath, O_CREAT | O_RDWR, 0o600)
    if lockFD < 0 {
        let err = errno
        return .failure(CodedError(
            code: err == ENOSPC ? "no_space" : "dest_unwritable",
            message: "无法打开导出目录进程锁（errno=\(err)）。"
        ))
    }
    if posixFlock(lockFD, LOCK_EX | LOCK_NB) != 0 {
        let err = errno
        Darwin.close(lockFD)
        if err == EWOULDBLOCK || err == EAGAIN {
            return .failure(CodedError(
                code: "busy",
                message: "导出目录正被另一个导出进程占用。"
            ))
        }
        return .failure(CodedError(
            code: "dest_unwritable",
            message: "无法获取导出目录进程锁（errno=\(err)）。"
        ))
    }
    return .success(lockFD)
}

private func releaseDirLock(_ lockFD: Int32) {
    _ = posixFlock(lockFD, LOCK_UN)
    Darwin.close(lockFD)
}

private struct PreviewItemResult {
    var ok: Bool
    var code: String
    var message: String
    var previewFilename: String?
    var previewWidth: Int?
    var previewHeight: Int?
    var bytesWritten: Int64
}

private final class PreviewWriteState: @unchecked Sendable {
    private let stateLock = NSLock()
    private var _previewWidth: Int?
    private var _previewHeight: Int?
    private var _bytesWritten: Int64 = 0

    func setResult(width: Int, height: Int, bytesWritten: Int64) {
        stateLock.lock()
        _previewWidth = width
        _previewHeight = height
        _bytesWritten = bytesWritten
        stateLock.unlock()
    }

    func snapshot() -> (width: Int?, height: Int?, bytesWritten: Int64) {
        stateLock.lock()
        defer { stateLock.unlock() }
        return (_previewWidth, _previewHeight, _bytesWritten)
    }
}

private func encodePreviewJPEG(_ image: NSImage, maxLongEdge: Int) -> (data: Data, width: Int, height: Int)? {
    guard let cgImage = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
        return nil
    }
    let srcW = cgImage.width
    let srcH = cgImage.height
    guard srcW > 0, srcH > 0 else { return nil }

    let finalCG: CGImage
    let outW: Int
    let outH: Int
    if max(srcW, srcH) > maxLongEdge {
        let scale = Double(maxLongEdge) / Double(max(srcW, srcH))
        outW = max(1, Int((Double(srcW) * scale).rounded()))
        outH = max(1, Int((Double(srcH) * scale).rounded()))
        let colorSpace = cgImage.colorSpace ?? CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: nil,
            width: outW,
            height: outH,
            bitsPerComponent: 8,
            bytesPerRow: 0,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
        ) else {
            return nil
        }
        ctx.interpolationQuality = .high
        ctx.draw(cgImage, in: CGRect(x: 0, y: 0, width: outW, height: outH))
        guard let scaled = ctx.makeImage() else {
            return nil
        }
        finalCG = scaled
    } else {
        finalCG = cgImage
        outW = srcW
        outH = srcH
    }

    let rep = NSBitmapImageRep(cgImage: finalCG)
    guard let jpeg = rep.representation(
        using: .jpeg,
        properties: [.compressionFactor: NSNumber(value: 0.85)]
    ) else {
        return nil
    }
    return (jpeg, outW, outH)
}

private func exportSinglePreview(
    _ asset: PHAsset,
    destURL: URL,
    sequence: Int,
    floorBytes: Int64
) -> PreviewItemResult {
    guard let initialAvail = availableCapacityBytes(at: destURL) else {
        return PreviewItemResult(
            ok: false,
            code: "space_unreadable",
            message: "无法读取目标卷可用空间。",
            previewFilename: nil,
            previewWidth: nil,
            previewHeight: nil,
            bytesWritten: 0
        )
    }
    if initialAvail < floorBytes {
        return PreviewItemResult(
            ok: false,
            code: "no_space",
            message: "磁盘可用空间低于底线，停止生成小图。",
            previewFilename: nil,
            previewWidth: nil,
            previewHeight: nil,
            bytesWritten: 0
        )
    }

    let stagedFilename = String(format: "preview_%04d.jpg", sequence)
    let finalURL = destURL.appendingPathComponent(stagedFilename)
    let partURL = destURL.appendingPathComponent(String(format: "%06d.part", sequence))
    if FileManager.default.fileExists(atPath: finalURL.path) || FileManager.default.fileExists(atPath: partURL.path) {
        return PreviewItemResult(
            ok: false,
            code: "dest_exists",
            message: "暂存小图文件已存在，拒绝覆盖。",
            previewFilename: nil,
            previewWidth: nil,
            previewHeight: nil,
            bytesWritten: 0
        )
    }

    let targetSize: CGSize
    if asset.pixelWidth > 0 && asset.pixelHeight > 0 {
        let pw = CGFloat(asset.pixelWidth)
        let ph = CGFloat(asset.pixelHeight)
        let maxEdge = CGFloat(previewMaxLongEdge)
        let longEdge = max(pw, ph)
        let scale = longEdge > maxEdge ? (maxEdge / longEdge) : 1.0
        targetSize = CGSize(width: max(1.0, floor(pw * scale)), height: max(1.0, floor(ph * scale)))
    } else {
        targetSize = CGSize(width: CGFloat(previewMaxLongEdge), height: CGFloat(previewMaxLongEdge))
    }

    let ioQueue = DispatchQueue(label: "local.production-desk.photos-album-export.preview-io")
    let notifyQueue = DispatchQueue(label: "local.production-desk.photos-album-export.preview-notify")
    let gate = TransferTerminationGate()
    let reqIDBox = LockedImageRequestID()
    let writeState = PreviewWriteState()
    let semaphore = DispatchSemaphore(value: 0)
    let manager = PHImageManager.default()

    func cancelActiveRequest() {
        let id = reqIDBox.get()
        if id != PHInvalidImageRequestID {
            manager.cancelImageRequest(id)
        }
    }

    func triggerTermination(_ outcome: TransferOutcome, shouldCancel: Bool) {
        guard gate.register(outcome) else { return }
        notifyQueue.async { semaphore.signal() }
        if shouldCancel { cancelActiveRequest() }
    }

    let watchdogQueue = DispatchQueue(label: "local.production-desk.photos-album-export.preview-watchdog")
    let watchdog = DispatchSource.makeTimerSource(queue: watchdogQueue)
    watchdog.schedule(deadline: .now() + 1.0, repeating: 1.0)
    watchdog.setEventHandler {
        if !gate.isTerminated && gate.idleSeconds() >= resourceIdleTimeoutSeconds {
            triggerTermination(
                .failed(code: "timeout", message: "单张小图超过 180 秒无进展，已取消。"),
                shouldCancel: true
            )
        }
    }
    watchdog.resume()

    let options = PHImageRequestOptions()
    options.isNetworkAccessAllowed = true
    options.deliveryMode = .highQualityFormat
    options.resizeMode = .exact
    options.isSynchronous = false
    options.progressHandler = { _, _, stop, _ in
        if gate.isTerminated {
            stop.pointee = true
            return
        }
        gate.touchActivity()
    }

    let reqID = manager.requestImage(
        for: asset,
        targetSize: targetSize,
        contentMode: .aspectFit,
        options: options
    ) { image, info in
        if gate.isTerminated {
            return
        }
        if let cancelled = info?[PHImageCancelledKey] as? Bool, cancelled {
            triggerTermination(
                .failed(code: "cancelled", message: "小图请求被取消。"),
                shouldCancel: false
            )
            return
        }
        if let err = info?[PHImageErrorKey] as? Error {
            let code = isNoSpaceError(err) ? "no_space" : "preview_failed"
            triggerTermination(
                .failed(code: code, message: err.localizedDescription),
                shouldCancel: false
            )
            return
        }
        if let degraded = info?[PHImageResultIsDegradedKey] as? Bool, degraded {
            gate.touchActivity()
            return
        }
        guard let img = image else {
            triggerTermination(
                .failed(code: "preview_empty", message: "未能获取到小图。"),
                shouldCancel: false
            )
            return
        }

        ioQueue.async {
            autoreleasepool {
                if gate.isTerminated {
                    return
                }
                gate.touchActivity()
                guard let encoded = encodePreviewJPEG(img, maxLongEdge: previewMaxLongEdge) else {
                    triggerTermination(
                        .failed(code: "encode_failed", message: "小图编码为 JPEG 失败。"),
                        shouldCancel: false
                    )
                    return
                }
                let jpegData = encoded.data

                guard let availBefore = availableCapacityBytes(at: destURL) else {
                    triggerTermination(
                        .failed(code: "space_unreadable", message: "写入小图前无法读取可用空间。"),
                        shouldCancel: false
                    )
                    return
                }
                if availBefore - Int64(jpegData.count) < floorBytes {
                    triggerTermination(
                        .failed(code: "no_space", message: "写入小图前剩余空间低于底线。"),
                        shouldCancel: false
                    )
                    return
                }

                let partFD = Darwin.open(partURL.path, O_CREAT | O_EXCL | O_WRONLY, 0o600)
                if partFD < 0 {
                    let err = errno
                    let code: String
                    if err == EEXIST {
                        code = "dest_exists"
                    } else if err == ENOSPC {
                        code = "no_space"
                    } else {
                        code = "write_failed"
                    }
                    triggerTermination(
                        .failed(code: code, message: "无法创建小图临时文件（errno=\(err)）。"),
                        shouldCancel: false
                    )
                    return
                }

                let handle = FileHandle(fileDescriptor: partFD, closeOnDealloc: false)
                do {
                    try handle.write(contentsOf: jpegData)
                } catch {
                    try? handle.close()
                    try? FileManager.default.removeItem(at: partURL)
                    let code = isNoSpaceError(error) ? "no_space" : "write_failed"
                    triggerTermination(
                        .failed(code: code, message: "写入小图失败：\(error.localizedDescription)"),
                        shouldCancel: false
                    )
                    return
                }

                let outcome = finishStagedFile(handle, from: partURL, to: finalURL, floorBytes: floorBytes, gate: gate)
                if outcome == .succeeded {
                    writeState.setResult(width: encoded.width, height: encoded.height, bytesWritten: Int64(jpegData.count))
                } else {
                    try? FileManager.default.removeItem(at: partURL)
                }
                triggerTermination(outcome, shouldCancel: false)
            }
        }
    }

    reqIDBox.set(reqID)
    if case .failed = gate.currentOutcome(), reqID != PHInvalidImageRequestID {
        manager.cancelImageRequest(reqID)
    }

    semaphore.wait()
    watchdog.cancel()

    let pSnap = writeState.snapshot()
    let outW = pSnap.width
    let outH = pSnap.height
    let written = pSnap.bytesWritten

    if case let .failed(errCode, errMsg) = gate.currentOutcome() {
        return PreviewItemResult(
            ok: false,
            code: errCode,
            message: errMsg,
            previewFilename: nil,
            previewWidth: nil,
            previewHeight: nil,
            bytesWritten: written
        )
    }

    return PreviewItemResult(
        ok: true,
        code: "ok",
        message: "ok",
        previewFilename: stagedFilename,
        previewWidth: outW,
        previewHeight: outH,
        bytesWritten: written
    )
}

private func loadExcludedAlbums(from path: String) -> Result<[String], SimpleError> {
    do {
        let data = try Data(contentsOf: URL(fileURLWithPath: path))
        let obj = try JSONSerialization.jsonObject(with: data)
        if let list = obj as? [String] {
            return .success(list)
        }
        if let dict = obj as? [String: Any], let list = dict["albums"] as? [String] {
            return .success(list)
        }
        return .failure(SimpleError(message: "exclude-albums-file must be a JSON array of strings or {\"albums\": [...]}"))
    } catch {
        return .failure(SimpleError(message: "failed to read exclude-albums-file: \(error.localizedDescription)"))
    }
}

private struct AlbumMembershipScan {
    let albumsByAsset: [String: [String]]
    let excludedIDs: Set<String>
    let unreadableAlbumAssets: Set<String>
    let membersUnreadable: Bool
}

private func collectAlbumMemberships(excludedAlbumNames: Set<String>) -> AlbumMembershipScan {
    var albumsSetByAsset: [String: Set<String>] = [:]
    var excluded: Set<String> = []
    var unreadableAlbumAssets: Set<String> = []
    var membersUnreadable = false

    let scopes: [(PHAssetCollectionType, PHAssetCollectionSubtype, Bool)] = [
        (.album, .any, true),
        (.smartAlbum, .any, false),
    ]
    for (colType, subType, recordUserTitle) in scopes {
        let cols = PHAssetCollection.fetchAssetCollections(with: colType, subtype: subType, options: nil)
        var colEnumerated = 0
        cols.enumerateObjects { collection, _, stop in
            colEnumerated += 1
            let assets = PHAsset.fetchAssets(in: collection, options: nil)
            let rawTitle = collection.localizedTitle?.trimmingCharacters(in: .whitespacesAndNewlines)
            let titleMissing = (rawTitle == nil || rawTitle!.isEmpty)
            let isExcluded = (!titleMissing && excludedAlbumNames.contains(rawTitle!))

            var assetEnumerated = 0
            assets.enumerateObjects { asset, _, _ in
                assetEnumerated += 1
                let lid = asset.localIdentifier
                if titleMissing {
                    unreadableAlbumAssets.insert(lid)
                    if !excludedAlbumNames.isEmpty {
                        excluded.insert(lid)
                    }
                } else {
                    if recordUserTitle || isExcluded {
                        albumsSetByAsset[lid, default: []].insert(rawTitle!)
                    }
                    if isExcluded {
                        excluded.insert(lid)
                    }
                }
            }
            if assetEnumerated != assets.count {
                membersUnreadable = true
                stop.pointee = true
            }
        }
        if colEnumerated != cols.count || membersUnreadable {
            membersUnreadable = true
            break
        }
    }

    var sortedByAsset: [String: [String]] = [:]
    sortedByAsset.reserveCapacity(albumsSetByAsset.count)
    for (aid, names) in albumsSetByAsset {
        sortedByAsset[aid] = names.sorted()
    }
    return AlbumMembershipScan(
        albumsByAsset: sortedByAsset,
        excludedIDs: excluded,
        unreadableAlbumAssets: unreadableAlbumAssets,
        membersUnreadable: membersUnreadable
    )
}

private func handlePreview(_ opts: CLIOptions) -> [String: Any] {
    let (status, timedOut) = resolveAuthorization(prompt: opts.prompt)
    let authStr = authorizationString(status)
    if timedOut {
        return [
            "ok": false,
            "mode": "preview",
            "code": "auth_timeout",
            "authorization": authStr,
            "message": "等待照片授权超时。",
        ]
    }
    guard status == .authorized else {
        return [
            "ok": false,
            "mode": "preview",
            "code": "auth_\(authStr)",
            "authorization": authStr,
            "limited": status == .limited,
            "message": status == .limited ? "当前仅为部分照片权限，无法扫描完整照片库。" : "未获得照片库访问权限。",
        ]
    }
    guard !opts.destPath.isEmpty else {
        return [
            "ok": false,
            "mode": "preview",
            "code": "invalid_argument",
            "authorization": authStr,
            "message": "preview 模式需要 --dest。",
        ]
    }

    var sinceDate: Date? = nil
    var untilDate: Date? = nil
    if !opts.since.isEmpty {
        guard let parsed = parseISO8601Date(opts.since) else {
            return [
                "ok": false,
                "mode": "preview",
                "code": "invalid_argument",
                "authorization": authStr,
                "message": "无效的 --since 时间格式。",
            ]
        }
        sinceDate = parsed
    }
    if !opts.until.isEmpty {
        guard let parsed = parseISO8601Date(opts.until) else {
            return [
                "ok": false,
                "mode": "preview",
                "code": "invalid_argument",
                "authorization": authStr,
                "message": "无效的 --until 时间格式。",
            ]
        }
        untilDate = parsed
    }
    if let s = sinceDate, let u = untilDate, s > u {
        return [
            "ok": false,
            "mode": "preview",
            "code": "invalid_argument",
            "authorization": authStr,
            "message": "--since 不能晚于 --until。",
        ]
    }

    var excludedNames: Set<String> = []
    if !opts.excludeAlbumsFilePath.isEmpty {
        switch loadExcludedAlbums(from: opts.excludeAlbumsFilePath) {
        case .success(let list):
            excludedNames = Set(list.filter { !$0.isEmpty })
        case .failure(let err):
            return [
                "ok": false,
                "mode": "preview",
                "code": "invalid_exclude_albums_file",
                "authorization": authStr,
                "message": err.message,
            ]
        }
    }

    var excludedAssetIDs: Set<String> = []
    if !opts.excludeIDsFilePath.isEmpty {
        switch loadIDs(from: opts.excludeIDsFilePath) {
        case .success(let list):
            excludedAssetIDs = Set(list.filter { !$0.isEmpty })
        case .failure(let err):
            return [
                "ok": false,
                "mode": "preview",
                "code": "invalid_exclude_ids_file",
                "authorization": authStr,
                "message": err.message,
            ]
        }
    }

    let destURL = URL(fileURLWithPath: opts.destPath, isDirectory: true)
    let lockFD: Int32
    switch acquireFileLock(at: destURL.appendingPathComponent(".app.lock").path) {
    case .success(let fd):
        lockFD = fd
    case .failure(let err):
        return [
            "ok": false,
            "mode": "preview",
            "code": err.code,
            "authorization": authStr,
            "message": err.message,
        ]
    }
    defer { releaseDirLock(lockFD) }

    let membership = collectAlbumMemberships(excludedAlbumNames: excludedNames)
    if membership.membersUnreadable {
        return [
            "ok": false,
            "mode": "preview",
            "code": "album_members_unreadable",
            "authorization": authStr,
            "limited": false,
            "message": "读取相册成员失败，已停止本次扫描。",
        ]
    }
    let albumsByAsset = membership.albumsByAsset
    let excludedIDs = membership.excludedIDs
    let unreadableAlbumAssets = membership.unreadableAlbumAssets

    let fetchOptions = PHFetchOptions()
    fetchOptions.includeHiddenAssets = false
    fetchOptions.includeAllBurstAssets = false
    fetchOptions.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: true)]

    var predicates: [NSPredicate] = [
        NSPredicate(
            format: "mediaType == %d OR mediaType == %d",
            PHAssetMediaType.image.rawValue,
            PHAssetMediaType.video.rawValue
        )
    ]
    if let s = sinceDate {
        predicates.append(NSPredicate(format: "creationDate >= %@", s as NSDate))
    }
    if let u = untilDate {
        predicates.append(NSPredicate(format: "creationDate <= %@", u as NSDate))
    }
    fetchOptions.predicate = NSCompoundPredicate(andPredicateWithSubpredicates: predicates)

    let fetched = PHAsset.fetchAssets(with: fetchOptions)
    var candidates: [PHAsset] = []
    var excludedCount = 0
    var alreadySeenCount = 0
    var hasMoreUnseen = false
    fetched.enumerateObjects { asset, _, stop in
        if asset.isHidden {
            return
        }
        if excludedIDs.contains(asset.localIdentifier) {
            excludedCount += 1
            return
        }
        if excludedAssetIDs.contains(asset.localIdentifier) {
            alreadySeenCount += 1
            return
        }
        if candidates.count >= opts.limit {
            hasMoreUnseen = true
            stop.pointee = true
            return
        }
        candidates.append(asset)
    }

    var itemResults: [[String: Any]] = []
    itemResults.reserveCapacity(candidates.count)
    var stoppedReason: String? = nil

    for (idx, asset) in candidates.enumerated() {
        let res = exportSinglePreview(
            asset,
            destURL: destURL,
            sequence: idx,
            floorBytes: opts.floorBytes
        )
        let loc = asset.location
        let albumsReadable = !unreadableAlbumAssets.contains(asset.localIdentifier)
        let row: [String: Any] = [
            "localIdentifier": asset.localIdentifier,
            "creationDate": iso8601String(asset.creationDate),
            "modificationDate": iso8601String(asset.modificationDate),
            "mediaType": mediaTypeString(asset.mediaType),
            "favorite": asset.isFavorite,
            "isLivePhoto": asset.mediaSubtypes.contains(.photoLive),
            "isScreenshot": asset.mediaSubtypes.contains(.photoScreenshot),
            "albumsReadable": albumsReadable,
            "albums": albumsReadable ? (albumsByAsset[asset.localIdentifier] ?? []) : NSNull(),
            "inExcludedAlbum": excludedIDs.contains(asset.localIdentifier),
            "hasLocation": loc != nil,
            "latitude": loc != nil ? loc!.coordinate.latitude : NSNull(),
            "longitude": loc != nil ? loc!.coordinate.longitude : NSNull(),
            "pixelWidth": asset.pixelWidth,
            "pixelHeight": asset.pixelHeight,
            "durationSec": asset.mediaType == .video ? asset.duration : NSNull(),
            "burstIdentifier": asset.burstIdentifier ?? NSNull(),
            "previewFilename": res.previewFilename ?? NSNull(),
            "previewWidth": res.previewWidth ?? NSNull(),
            "previewHeight": res.previewHeight ?? NSNull(),
            "bytesWritten": res.bytesWritten,
            "ok": res.ok,
            "code": res.code,
            "message": res.message,
        ]
        itemResults.append(row)
        if !res.ok && (res.code == "no_space" || res.code == "space_unreadable") {
            stoppedReason = res.code
            break
        }
    }

    let okCount = itemResults.filter { ($0["ok"] as? Bool) == true }.count
    let failCount = itemResults.count - okCount
    let overallOK = (stoppedReason == nil)
    let overallCode: String
    if let reason = stoppedReason {
        overallCode = reason
    } else if failCount > 0 {
        overallCode = "partial_failed"
    } else {
        overallCode = "ok"
    }

    let truncated = hasMoreUnseen || (stoppedReason != nil)
    return [
        "ok": overallOK,
        "mode": "preview",
        "code": overallCode,
        "authorization": authStr,
        "limited": false,
        "excluded_count": excludedCount,
        "already_seen_count": alreadySeenCount,
        "truncated": truncated,
        "stopped_reason": stoppedReason ?? NSNull(),
        "total_count": itemResults.count,
        "previewed_count": okCount,
        "failed_count": failCount,
        "items": itemResults,
    ]
}

private struct AlbumAddItemSpec {
    let localIdentifier: String
    let checkModification: Bool
    let expectedModificationDate: String?
}

private func loadAlbumAddSpecs(from path: String) -> Result<[AlbumAddItemSpec], SimpleError> {
    do {
        let data = try Data(contentsOf: URL(fileURLWithPath: path))
        let obj = try JSONSerialization.jsonObject(with: data)
        guard let dict = obj as? [String: Any], let items = dict["items"] as? [[String: Any]] else {
            return .failure(SimpleError(message: "ids-file must be {\"items\": [{\"localIdentifier\": ..., \"modificationDate\": ...}]}"))
        }
        var specs: [AlbumAddItemSpec] = []
        for entry in items {
            guard let lid = entry["localIdentifier"] as? String, !lid.isEmpty else {
                return .failure(SimpleError(message: "each item must have a non-empty localIdentifier"))
            }
            guard entry.keys.contains("modificationDate") else {
                return .failure(SimpleError(message: "each item must explicitly include modificationDate (string or null)"))
            }
            let modVal: String?
            if let str = entry["modificationDate"] as? String {
                modVal = str
            } else if entry["modificationDate"] is NSNull {
                modVal = nil
            } else {
                return .failure(SimpleError(message: "modificationDate must be string or null"))
            }
            specs.append(AlbumAddItemSpec(
                localIdentifier: lid,
                checkModification: true,
                expectedModificationDate: modVal
            ))
        }
        return .success(specs)
    } catch {
        return .failure(SimpleError(message: "failed to read ids-file: \(error.localizedDescription)"))
    }
}

private func handleAlbumAdd(_ opts: CLIOptions) -> [String: Any] {
    guard allowedWriteAlbums.contains(opts.album) else {
        return [
            "ok": false,
            "mode": "album-add",
            "code": "album_not_allowed",
            "album": opts.album,
            "message": "相册名不在白名单内，只允许写入「特别好」或「建议删」。",
        ]
    }
    guard !opts.idsFilePath.isEmpty else {
        return [
            "ok": false,
            "mode": "album-add",
            "code": "invalid_argument",
            "album": opts.album,
            "message": "album-add 模式需要 --ids-file。",
        ]
    }

    guard let deadline = opts.deadline else {
        return ["ok": false, "code": "invalid_argument", "message": "缺少写入截止时间。"]
    }
    if opts.album == "建议删" {
        guard URL(fileURLWithPath: opts.appLockPath).lastPathComponent == ".cut-album.app.lock" else {
            return ["ok": false, "code": "invalid_argument", "message": "缺少相册写入锁。"]
        }
        // Intentionally leave this descriptor open. The OS releases it only at process exit.
        if case .failure(let error) = acquireFileLock(at: opts.appLockPath) {
            return ["ok": false, "code": error.code == "busy" ? "previous_write_running" : error.code,
                    "message": "暂时无法独占写入「建议删」，请稍后重试。"]
        }
    }

    let specs: [AlbumAddItemSpec]
    switch loadAlbumAddSpecs(from: opts.idsFilePath) {
    case .success(let parsed):
        specs = parsed
    case .failure(let err):
        return [
            "ok": false,
            "mode": "album-add",
            "code": "invalid_ids_file",
            "album": opts.album,
            "message": err.message,
        ]
    }

    let (status, timedOut) = resolveAuthorization(prompt: opts.prompt)
    let authStr = authorizationString(status)
    if timedOut {
        return [
            "ok": false,
            "mode": "album-add",
            "code": "auth_timeout",
            "authorization": authStr,
            "album": opts.album,
            "message": "等待照片授权超时。",
        ]
    }
    guard status == .authorized else {
        return [
            "ok": false,
            "mode": "album-add",
            "code": "auth_\(authStr)",
            "authorization": authStr,
            "limited": status == .limited,
            "album": opts.album,
            "message": status == .limited ? "当前仅为部分照片权限，拒绝写入相册。" : "未获得照片库访问权限。",
        ]
    }

    let existingCollection: PHAssetCollection?
    var existingIDs: Set<String> = []
    switch lookupUserAlbum(named: opts.album) {
    case .ambiguous(let count):
        return [
            "ok": false,
            "mode": "album-add",
            "code": "album_ambiguous",
            "authorization": authStr,
            "limited": false,
            "album": opts.album,
            "album_count": count,
            "message": "存在多个同名相册，拒绝写入。",
        ]
    case .found(let collection):
        existingCollection = collection
        let existingAssets = PHAsset.fetchAssets(in: collection, options: nil)
        existingAssets.enumerateObjects { asset, _, _ in
            existingIDs.insert(asset.localIdentifier)
        }
    case .notFound:
        existingCollection = nil
    }

    // Item 2: For 「建议删」, re-verify right before writing that every existing member belongs to this batch list.
    if opts.album == "建议删" && !existingIDs.isEmpty {
        let requestedIDSet = Set(specs.map { $0.localIdentifier })
        let foreignIDs = existingIDs.subtracting(requestedIDSet)
        if !foreignIDs.isEmpty {
            return [
                "ok": false,
                "mode": "album-add",
                "code": "cut_album_not_empty",
                "authorization": authStr,
                "limited": false,
                "album": opts.album,
                "existing_count": existingIDs.count,
                "foreign_count": foreignIDs.count,
                "message": "「建议删」相册已有不属于本次名单的照片，拒绝写入。",
            ]
        }
    }

    var seenRequestIDs: Set<String> = []
    var assetsToAdd: [PHAsset] = []
    var addedIDs: [String] = []
    var skippedExistingIDs: [String] = []
    var skippedModifiedIDs: [String] = []
    var notFoundIDs: [String] = []
    var itemRows: [[String: Any]] = []

    let assetFetchOpts = PHFetchOptions()
    assetFetchOpts.includeHiddenAssets = false

    for spec in specs {
        if seenRequestIDs.contains(spec.localIdentifier) {
            continue
        }
        seenRequestIDs.insert(spec.localIdentifier)

        let fetched = PHAsset.fetchAssets(withLocalIdentifiers: [spec.localIdentifier], options: assetFetchOpts)
        guard let asset = fetched.firstObject, !asset.isHidden else {
            notFoundIDs.append(spec.localIdentifier)
            itemRows.append([
                "localIdentifier": spec.localIdentifier,
                "status": "not_found",
                "code": "asset_not_found",
            ])
            continue
        }

        if spec.checkModification && !modificationDatesMatch(
            expected: spec.expectedModificationDate,
            actual: asset.modificationDate
        ) {
            skippedModifiedIDs.append(spec.localIdentifier)
            itemRows.append([
                "localIdentifier": spec.localIdentifier,
                "status": "skipped_modified",
                "code": "asset_modified",
                "expectedModificationDate": spec.expectedModificationDate ?? NSNull(),
                "actualModificationDate": iso8601String(asset.modificationDate),
            ])
            continue
        }

        if existingIDs.contains(asset.localIdentifier) {
            skippedExistingIDs.append(asset.localIdentifier)
            itemRows.append([
                "localIdentifier": asset.localIdentifier,
                "status": "skipped_existing",
                "code": "already_in_album",
            ])
            continue
        }

        assetsToAdd.append(asset)
        addedIDs.append(asset.localIdentifier)
        itemRows.append([
            "localIdentifier": asset.localIdentifier,
            "status": "added",
            "code": "ok",
        ])
    }

    var albumCreated = false
    var changeRequestMissing = false
    if !assetsToAdd.isEmpty {
        do {
            guard Date().timeIntervalSince1970 < deadline else {
                return ["ok": false, "code": "helper_timeout", "message": "写入已超时，未更改相册。"]
            }
            try PHPhotoLibrary.shared().performChangesAndWait {
                if let collection = existingCollection {
                    guard let request = PHAssetCollectionChangeRequest(for: collection) else {
                        changeRequestMissing = true
                        return
                    }
                    request.addAssets(assetsToAdd as NSArray)
                } else {
                    let request = PHAssetCollectionChangeRequest.creationRequestForAssetCollection(withTitle: opts.album)
                    request.addAssets(assetsToAdd as NSArray)
                    albumCreated = true
                }
            }
        } catch {
            return [
                "ok": false,
                "mode": "album-add",
                "code": "album_write_failed",
                "authorization": authStr,
                "limited": false,
                "album": opts.album,
                "message": "写入相册失败：\(error.localizedDescription)",
            ]
        }
        if changeRequestMissing {
            return [
                "ok": false,
                "mode": "album-add",
                "code": "album_write_failed",
                "authorization": authStr,
                "limited": false,
                "album": opts.album,
                "message": "无法创建相册写入请求。",
            ]
        }
    }

    // Item 6: Re-lookup unique album after write and verify member ID set equals expected.
    let expectedMemberSet: Set<String> = (opts.album == "建议删")
        ? Set(addedIDs).union(Set(skippedExistingIDs))
        : existingIDs.union(Set(addedIDs))

    let verifiedMembers: [String]
    if !expectedMemberSet.isEmpty || existingCollection != nil {
        switch lookupUserAlbum(named: opts.album) {
        case .found(let updatedCollection):
            var actualIDs: Set<String> = []
            let fetchedAfter = PHAsset.fetchAssets(in: updatedCollection, options: nil)
            fetchedAfter.enumerateObjects { asset, _, _ in
                actualIDs.insert(asset.localIdentifier)
            }
            if actualIDs != expectedMemberSet {
                return [
                    "ok": false,
                    "mode": "album-add",
                    "code": "readback_mismatch",
                    "authorization": authStr,
                    "limited": false,
                    "album": opts.album,
                    "expected_count": expectedMemberSet.count,
                    "actual_count": actualIDs.count,
                    "message": "写入后重读相册成员集合与预期不一致。",
                ]
            }
            verifiedMembers = actualIDs.sorted()
        case .notFound:
            return [
                "ok": false,
                "mode": "album-add",
                "code": "readback_mismatch",
                "authorization": authStr,
                "limited": false,
                "album": opts.album,
                "message": "写入后找不到目标相册，核对失败。",
            ]
        case .ambiguous(let count):
            return [
                "ok": false,
                "mode": "album-add",
                "code": "readback_mismatch",
                "authorization": authStr,
                "limited": false,
                "album": opts.album,
                "album_count": count,
                "message": "写入后存在多个同名相册，核对失败。",
            ]
        }
    } else {
        verifiedMembers = []
    }

    let skippedCount = skippedExistingIDs.count + skippedModifiedIDs.count
    return [
        "ok": true,
        "mode": "album-add",
        "code": "ok",
        "authorization": authStr,
        "limited": false,
        "album": opts.album,
        "album_created": albumCreated,
        "readback_verified": true,
        "album_total_count": verifiedMembers.count,
        "album_member_ids": verifiedMembers,
        "requested_count": seenRequestIDs.count,
        "added_count": addedIDs.count,
        "skipped_count": skippedCount,
        "skipped_existing_count": skippedExistingIDs.count,
        "skipped_modified_count": skippedModifiedIDs.count,
        "not_found_count": notFoundIDs.count,
        "added_ids": addedIDs,
        "skipped_existing_ids": skippedExistingIDs,
        "skipped_modified_ids": skippedModifiedIDs,
        "not_found_ids": notFoundIDs,
        "items": itemRows,
    ]
}

private func loadIDs(from path: String) -> Result<[String], SimpleError> {
    do {
        let data = try Data(contentsOf: URL(fileURLWithPath: path))
        let obj = try JSONSerialization.jsonObject(with: data)
        if let list = obj as? [String] {
            return .success(list)
        }
        if let dict = obj as? [String: Any], let list = dict["ids"] as? [String] {
            return .success(list)
        }
        return .failure(SimpleError(message: "ids-file must be a JSON array of strings or {\"ids\": [...]}"))
    } catch {
        return .failure(SimpleError(message: "failed to read ids-file: \(error.localizedDescription)"))
    }
}

private func handleExport(_ opts: CLIOptions) -> [String: Any] {
    let (status, timedOut) = resolveAuthorization(prompt: opts.prompt)
    let authStr = authorizationString(status)
    if timedOut {
        return [
            "ok": false,
            "mode": "export",
            "code": "auth_timeout",
            "authorization": authStr,
            "message": "等待照片授权超时。",
        ]
    }
    guard status == .authorized || status == .limited else {
        return [
            "ok": false,
            "mode": "export",
            "code": "auth_\(authStr)",
            "authorization": authStr,
            "message": "未获得照片库访问权限。",
        ]
    }
    guard !opts.destPath.isEmpty, !opts.idsFilePath.isEmpty else {
        return [
            "ok": false,
            "mode": "export",
            "code": "invalid_argument",
            "authorization": authStr,
            "message": "export 模式需要 --dest 和 --ids-file。",
        ]
    }

    let ids: [String]
    switch loadIDs(from: opts.idsFilePath) {
    case .success(let parsed):
        ids = parsed
    case .failure(let err):
        return [
            "ok": false,
            "mode": "export",
            "code": "invalid_ids_file",
            "authorization": authStr,
            "message": err.message,
        ]
    }

    let destURL = URL(fileURLWithPath: opts.destPath, isDirectory: true)
    let lockFD: Int32
    switch acquireFileLock(at: destURL.appendingPathComponent(".app.lock").path) {
    case .success(let fd):
        lockFD = fd
    case .failure(let err):
        return [
            "ok": false,
            "mode": "export",
            "code": err.code,
            "authorization": authStr,
            "message": err.message,
        ]
    }
    defer { releaseDirLock(lockFD) }

    var itemResults: [[String: Any]] = []
    var stoppedReason: String? = nil

    var serial = 0
    for localId in ids {
        let fetched = PHAsset.fetchAssets(withLocalIdentifiers: [localId], options: nil)
        guard let asset = fetched.firstObject else {
            itemResults.append([
                "localIdentifier": localId,
                "ok": false,
                "code": "asset_not_found",
                "message": "照片库中找不到该条目。",
                "resources": [],
            ])
            continue
        }

        let allResources = PHAssetResource.assetResources(for: asset)
        let selected = allResources.filter { exportableResourceTypes.contains($0.type) }
        if selected.isEmpty {
            itemResults.append([
                "localIdentifier": asset.localIdentifier,
                "creationDate": iso8601String(asset.creationDate),
                "modificationDate": iso8601String(asset.modificationDate),
                "mediaType": mediaTypeString(asset.mediaType),
                "isLivePhoto": asset.mediaSubtypes.contains(.photoLive),
                "ok": false,
                "code": "no_exportable_resources",
                "message": "该条目没有可导出的原片或已修资源。",
                "resources": [],
            ])
            continue
        }

        var exportedRows: [[String: Any]] = []
        var createdFiles: [URL] = []
        var itemFailureCode: String? = nil
        var itemFailureMsg: String? = nil

        for resource in selected {
            let typeName = resourceTypeString(resource.type)
            let stagedName = String(format: "%06d", serial)
            serial += 1
            let res = exportSingleResource(
                resource,
                destURL: destURL,
                stagedFilename: stagedName,
                floorBytes: opts.floorBytes
            )
            if res.ok, let staged = res.stagedFilename {
                createdFiles.append(destURL.appendingPathComponent(staged))
                exportedRows.append([
                    "type": typeName,
                    "originalFilename": resource.originalFilename,
                    "stagedFilename": staged,
                    "bytesWritten": res.bytesWritten,
                    "fileSize": res.fileSize ?? NSNull(),
                ])
            } else {
                itemFailureCode = res.code
                itemFailureMsg = res.message
                break
            }
        }

        if let failCode = itemFailureCode {
            for url in createdFiles {
                try? FileManager.default.removeItem(at: url)
            }
            itemResults.append([
                "localIdentifier": asset.localIdentifier,
                "creationDate": iso8601String(asset.creationDate),
                "modificationDate": iso8601String(asset.modificationDate),
                "mediaType": mediaTypeString(asset.mediaType),
                "isLivePhoto": asset.mediaSubtypes.contains(.photoLive),
                "ok": false,
                "code": failCode,
                "message": itemFailureMsg ?? "导出失败。",
                "resources": [],
            ])
            if failCode == "no_space" || failCode == "space_unreadable" {
                stoppedReason = failCode
                break
            }
        } else {
            itemResults.append([
                "localIdentifier": asset.localIdentifier,
                "creationDate": iso8601String(asset.creationDate),
                "modificationDate": iso8601String(asset.modificationDate),
                "mediaType": mediaTypeString(asset.mediaType),
                "isLivePhoto": asset.mediaSubtypes.contains(.photoLive),
                "ok": true,
                "code": "ok",
                "message": "ok",
                "resources": exportedRows,
            ])
        }
    }

    let okCount = itemResults.filter { ($0["ok"] as? Bool) == true }.count
    let failCount = itemResults.count - okCount
    let overallOK = (stoppedReason == nil) && (failCount == 0)
    let overallCode: String
    if let reason = stoppedReason {
        overallCode = reason
    } else if failCount > 0 {
        overallCode = "partial_failed"
    } else {
        overallCode = "ok"
    }

    return [
        "ok": overallOK,
        "mode": "export",
        "code": overallCode,
        "authorization": authStr,
        "limited": status == .limited,
        "album": opts.album,
        "stopped_reason": stoppedReason ?? NSNull(),
        "requested_count": ids.count,
        "exported_count": okCount,
        "failed_count": failCount,
        "items": itemResults,
    ]
}

private func handleFilmCheck(_ opts: CLIOptions) -> [String: Any] {
    let (status, timedOut) = resolveAuthorization(prompt: opts.prompt)
    let authStr = authorizationString(status)
    if timedOut {
        return [
            "ok": false,
            "mode": "film-check",
            "code": "auth_timeout",
            "authorization": authStr,
            "message": "等待照片授权超时。",
        ]
    }
    guard status == .authorized else {
        return [
            "ok": false,
            "mode": "film-check",
            "code": "auth_\(authStr)",
            "authorization": authStr,
            "limited": status == .limited,
            "message": status == .limited ? "当前仅为部分照片权限，无法完整核对导入结果。" : "未获得照片库访问权限。",
        ]
    }

    if !opts.assetID.isEmpty {
        let fetched = PHAsset.fetchAssets(withLocalIdentifiers: [opts.assetID], options: nil)
        if let asset = fetched.firstObject, asset.mediaType == .video {
            return [
                "ok": true,
                "mode": "film-check",
                "code": "ok",
                "authorization": authStr,
                "limited": false,
                "state": "present",
                "matched_count": 1,
                "localIdentifier": asset.localIdentifier,
            ]
        }
        return [
            "ok": true,
            "mode": "film-check",
            "code": "ok",
            "authorization": authStr,
            "limited": false,
            "state": "absent",
            "matched_count": 0,
        ]
    }

    guard !opts.expectedFilename.isEmpty, let expectedSize = opts.expectedSize, expectedSize > 0 else {
        return [
            "ok": false,
            "mode": "film-check",
            "code": "invalid_argument",
            "authorization": authStr,
            "message": "film-check 需要 --asset-id 或 --expected-filename 与 --expected-size。",
        ]
    }

    let fetched = PHAsset.fetchAssets(with: .video, options: nil)
    var matchedIDs: [String] = []
    var sizeUnreadable = false
    fetched.enumerateObjects { asset, _, _ in
        let resources = PHAssetResource.assetResources(for: asset)
        for resource in resources where resource.type == .video {
            guard resource.originalFilename == opts.expectedFilename else { continue }
            guard let size = resourceFileSize(resource) else {
                sizeUnreadable = true
                continue
            }
            if size == expectedSize {
                matchedIDs.append(asset.localIdentifier)
                break
            }
        }
    }

    if matchedIDs.count == 1 {
        return [
            "ok": true,
            "mode": "film-check",
            "code": "ok",
            "authorization": authStr,
            "limited": false,
            "state": "present",
            "matched_count": 1,
            "localIdentifier": matchedIDs[0],
        ]
    }
    if matchedIDs.count > 1 {
        return [
            "ok": true,
            "mode": "film-check",
            "code": "ok",
            "authorization": authStr,
            "limited": false,
            "state": "ambiguous",
            "matched_count": matchedIDs.count,
        ]
    }
    return [
        "ok": true,
        "mode": "film-check",
        "code": "ok",
        "authorization": authStr,
        "limited": false,
        "state": sizeUnreadable ? "unknown" : "absent",
        "matched_count": 0,
    ]
}

private func handleFilmImport(_ opts: CLIOptions) -> [String: Any] {
    guard !opts.videoPath.isEmpty else {
        return [
            "ok": false,
            "mode": "film-import",
            "code": "invalid_argument",
            "message": "film-import 模式需要 --video。",
        ]
    }
    guard let deadline = opts.deadline else {
        return [
            "ok": false,
            "mode": "film-import",
            "code": "invalid_argument",
            "message": "缺少导入截止时间。",
        ]
    }
    guard URL(fileURLWithPath: opts.appLockPath).lastPathComponent == ".film-import.app.lock" else {
        return [
            "ok": false,
            "mode": "film-import",
            "code": "invalid_argument",
            "message": "缺少成片导入进程锁。",
        ]
    }

    var fileStat = Darwin.stat()
    if Darwin.lstat(opts.videoPath, &fileStat) != 0 {
        let err = errno
        return [
            "ok": false,
            "mode": "film-import",
            "code": err == ENOENT ? "film_missing" : "film_unreadable",
            "message": err == ENOENT ? "找不到要导入的成片文件。" : "成片文件无法读取。",
        ]
    }
    guard (fileStat.st_mode & S_IFMT) == S_IFREG else {
        return [
            "ok": false,
            "mode": "film-import",
            "code": "path_out_of_bounds",
            "message": "成片路径不是普通文件，拒绝导入。",
        ]
    }
    let fileSize = Int64(fileStat.st_size)
    guard fileSize > 0 else {
        return [
            "ok": false,
            "mode": "film-import",
            "code": "film_content_mismatch",
            "message": "成片文件为空，拒绝导入。",
        ]
    }
    if let expectedSize = opts.expectedSize, fileSize != expectedSize {
        return [
            "ok": false,
            "mode": "film-import",
            "code": "film_content_mismatch",
            "message": "成片文件大小与记录不一致，拒绝导入。",
        ]
    }
    guard Date().timeIntervalSince1970 < deadline else {
        return [
            "ok": false,
            "mode": "film-import",
            "code": "helper_timeout",
            "message": "导入已超时，未写入照片库。",
        ]
    }

    // Intentionally leave this descriptor open. The OS releases it only at process exit.
    if case .failure(let error) = acquireFileLock(at: opts.appLockPath) {
        return [
            "ok": false,
            "mode": "film-import",
            "code": error.code == "busy" ? "previous_write_running" : error.code,
            "message": "上一次成片导入尚未结束，请稍后重试。",
        ]
    }

    let (status, timedOut) = resolveAuthorization(prompt: opts.prompt)
    let authStr = authorizationString(status)
    if timedOut {
        return [
            "ok": false,
            "mode": "film-import",
            "code": "auth_timeout",
            "authorization": authStr,
            "message": "等待照片授权超时。",
        ]
    }
    guard status == .authorized else {
        return [
            "ok": false,
            "mode": "film-import",
            "code": "auth_\(authStr)",
            "authorization": authStr,
            "limited": status == .limited,
            "message": status == .limited ? "当前仅为部分照片权限，拒绝导入成片。" : "未获得照片库访问权限。",
        ]
    }

    guard Date().timeIntervalSince1970 < deadline else {
        return [
            "ok": false,
            "mode": "film-import",
            "code": "helper_timeout",
            "authorization": authStr,
            "message": "导入已超时，未写入照片库。",
        ]
    }

    let videoURL = URL(fileURLWithPath: opts.videoPath)
    var createdAssetID: String? = nil
    do {
        try PHPhotoLibrary.shared().performChangesAndWait {
            let request = PHAssetChangeRequest.creationRequestForAssetFromVideo(atFileURL: videoURL)
            createdAssetID = request?.placeholderForCreatedAsset?.localIdentifier
        }
    } catch {
        let code = isNoSpaceError(error) ? "no_space" : "import_failed"
        return [
            "ok": false,
            "mode": "film-import",
            "code": code,
            "authorization": authStr,
            "limited": false,
            "message": "导入成片到照片库失败。",
        ]
    }

    guard let assetID = createdAssetID, !assetID.isEmpty else {
        return [
            "ok": false,
            "mode": "film-import",
            "code": "readback_mismatch",
            "authorization": authStr,
            "limited": false,
            "message": "未拿到新导入成片的本地标识，请先核对照片库。",
        ]
    }

    let fetched = PHAsset.fetchAssets(withLocalIdentifiers: [assetID], options: nil)
    guard let created = fetched.firstObject, created.mediaType == .video else {
        return [
            "ok": false,
            "mode": "film-import",
            "code": "readback_mismatch",
            "authorization": authStr,
            "limited": false,
            "localIdentifier": assetID,
            "message": "导入后回读照片库未确认到该成片，请先核对。",
        ]
    }

    return [
        "ok": true,
        "mode": "film-import",
        "code": "ok",
        "authorization": authStr,
        "limited": false,
        "localIdentifier": created.localIdentifier,
        "readback_verified": true,
        "byteSize": fileSize,
    ]
}

private func runHelper() -> Int32 {
    let parsed = parseArguments(CommandLine.arguments)
    switch parsed {
    case .failure(let err):
        if let idx = CommandLine.arguments.firstIndex(of: "--result"), idx + 1 < CommandLine.arguments.count {
            let resultPath = CommandLine.arguments[idx + 1]
            _ = writeJSONAtomic([
                "ok": false,
                "code": "invalid_argument",
                "message": err.message,
            ], to: resultPath)
        }
        return 2
    case .success(let opts):
        let payload: [String: Any]
        switch opts.mode {
        case "status":
            payload = handleStatus(opts)
        case "list":
            payload = handleList(opts)
        case "export":
            payload = handleExport(opts)
        case "preview":
            payload = handlePreview(opts)
        case "album-add":
            payload = handleAlbumAdd(opts)
        case "people-album":
            guard URL(fileURLWithPath: opts.appLockPath).lastPathComponent == ".people-albums.app.lock",
                  case .success(let fd) = acquireFileLock(at: opts.appLockPath) else {
                payload = ["ok": false, "code": "album_busy"]
                break
            }
            defer { releaseDirLock(fd) }
            payload = handlePeopleAlbum(path: opts.idsFilePath, deadline: opts.deadline)
        case "film-import":
            payload = handleFilmImport(opts)
        case "film-check":
            payload = handleFilmCheck(opts)
        default:
            payload = [
                "ok": false,
                "code": "invalid_argument",
                "message": "unsupported mode",
            ]
        }
        let wrote = writeJSONAtomic(payload, to: opts.resultPath)
        if !wrote.ok {
            return wrote.noSpace ? 28 : 3
        }
        return (payload["ok"] as? Bool) == true ? 0 : 1
    }
}

// PHImageManager 固定在主线程回调；主线程必须空着，否则等图时互相卡死。
@main
private enum PhotosAlbumApp {
    static func main() {
        DispatchQueue.global(qos: .userInitiated).async { exit(runHelper()) }
        dispatchMain()
    }
}
