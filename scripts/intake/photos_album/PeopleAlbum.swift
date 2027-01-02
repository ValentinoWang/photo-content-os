import Foundation
import Photos

private func peopleError(_ code: String) -> [String: Any] {
    ["ok": false, "code": code]
}

private func regularAlbums() -> [PHAssetCollection] {
    let result = PHAssetCollection.fetchAssetCollections(with: .album, subtype: .albumRegular, options: nil)
    return (0..<result.count).map { result.object(at: $0) }
}

private func albumContents(_ album: PHAssetCollection) -> [String: Any] {
    // Include hidden members here so previously managed ones can be removed.
    let options = PHFetchOptions()
    options.includeHiddenAssets = true
    let members = PHAsset.fetchAssets(in: album, options: options)
    let ids = (0..<members.count).map { members.object(at: $0).localIdentifier }
    return ["id": album.localIdentifier, "title": album.localizedTitle ?? "", "assets": ids]
}

private func peopleAssets(_ ids: [String], visibleOnly: Bool) -> [PHAsset] {
    let options = PHFetchOptions()
    options.includeHiddenAssets = !visibleOnly
    var assets: [PHAsset] = []
    for start in stride(from: 0, to: ids.count, by: 500) {
        let batch = Array(ids[start..<min(start + 500, ids.count)])
        let fetched = PHAsset.fetchAssets(withLocalIdentifiers: batch, options: options)
        for index in 0..<fetched.count {
            let asset = fetched.object(at: index)
            if !visibleOnly || (asset.mediaType == .image && !asset.isHidden) {
                assets.append(asset)
            }
        }
    }
    return assets
}

private func commitPeopleAlbum(_ album: PHAssetCollection?, title: String,
                               add: [PHAsset], remove: [PHAsset]) throws {
    try PHPhotoLibrary.shared().performChangesAndWait {
        if let album = album {
            guard let change = PHAssetCollectionChangeRequest(for: album) else { return }
            change.title = title
            if !add.isEmpty { change.addAssets(add as NSArray) }
            if !remove.isEmpty { change.removeAssets(remove as NSArray) }
        } else {
            let change = PHAssetCollectionChangeRequest.creationRequestForAssetCollection(withTitle: title)
            if !add.isEmpty { change.addAssets(add as NSArray) }
        }
    }
}

func handlePeopleAlbum(path: String, deadline: TimeInterval?) -> [String: Any] {
    guard PHPhotoLibrary.authorizationStatus(for: .readWrite) == .authorized else {
        return peopleError("authorization_denied")
    }
    guard let deadline = deadline, !path.isEmpty,
          let data = try? Data(contentsOf: URL(fileURLWithPath: path)),
          let request = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
          let action = request["action"] as? String else { return peopleError("invalid_argument") }

    let all = regularAlbums()
    if action == "read" {
        guard let ids = request["ids"] as? [String], let titles = request["titles"] as? [String],
              let assets = request["assets"] as? [String] else { return peopleError("invalid_argument") }
        let known = Set(ids), names = Set(titles)
        let albums = all.filter { known.contains($0.localIdentifier) || names.contains($0.localizedTitle ?? "") }
        let visible = peopleAssets(assets, visibleOnly: true).map { $0.localIdentifier }
        return ["ok": true, "albums": albums.map(albumContents), "visible": visible]
    }

    guard action == "write", let title = request["title"] as? String, title.hasPrefix("人物·"),
          let target = request["target"] as? String, target.hasPrefix("人物·"),
          let add = request["add"] as? [String], let remove = request["remove"] as? [String],
          add.count + remove.count <= 500, Set(add).isDisjoint(with: remove) else {
        return peopleError("invalid_argument")
    }
    let album: PHAssetCollection?
    if let id = request["id"] as? String {
        guard title == target, let existing = all.first(where: { $0.localIdentifier == id }),
              existing.localizedTitle?.hasPrefix("人物·") == true else { return peopleError("album_missing") }
        album = existing
    } else {
        guard request["id"] is NSNull, remove.isEmpty,
              title.range(of: "^人物·同步中·[0-9a-f]{32}$", options: .regularExpression) != nil else { return peopleError("invalid_argument") }
        album = nil
    }
    if all.contains(where: {
        $0.localIdentifier != album?.localIdentifier && ($0.localizedTitle == target || $0.localizedTitle == title)
    }) { return peopleError("album_conflict") }

    let additions = peopleAssets(add, visibleOnly: true)
    let removals = peopleAssets(remove, visibleOnly: false)
    guard additions.count == add.count, removals.count == remove.count else {
        return peopleError("assets_changed")
    }
    guard Date().timeIntervalSince1970 < deadline else { return peopleError("helper_timeout") }
    do {
        try commitPeopleAlbum(album, title: title, add: additions, remove: removals)
    } catch {
        return peopleError("album_write_failed")
    }
    let matches = regularAlbums().filter { $0.localizedTitle == title }
    guard matches.count == 1, let actual = matches.first,
          album == nil || actual.localIdentifier == album?.localIdentifier else {
        return peopleError("album_readback_failed")
    }
    return ["ok": true, "album": albumContents(actual)]
}
