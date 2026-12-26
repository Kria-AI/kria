import SwiftUI

/// KRI-1741: a generated scene that is a clip of a Montage (`app/services/scene_clips.py`). It plays whole, muted and
/// between hard cuts. The creator may move it; everything else about it is changed by Undo or by asking Kria.
extension EditorTimelineSlot {
    /// `slot_id` is `scene-<asset uuid>`. The UUID keeps a creator's or the planner's own id from reading as a scene.
    static func isSceneClip(id: String) -> Bool {
        id.hasPrefix("scene-") && UUID(uuidString: String(id.dropFirst("scene-".count))) != nil
    }

    var isSceneClip: Bool { id.map(Self.isSceneClip(id:)) ?? false }
}

extension EditorDocument {
    /// Holds a creator's edit of `before` to what a scene clip allows: every scene is still there with the row it had,
    /// only its place may differ, and both its edges are cuts. False refuses the whole edit: it took a scene out, or
    /// put scene footage in another clip (a split, a copy, a replacement), which the server would refuse at Save.
    mutating func keepSceneClips(of before: EditorDocument) -> Bool {
        let scenes = before.clips.filter { $0.isSceneClip && !$0.removed }
        guard !scenes.isEmpty else { return true }
        let sources = Set(scenes.map(\.clipIndex))
        func borrowed(_ document: EditorDocument) -> Int {
            document.clips.filter { !$0.isSceneClip && !$0.removed && sources.contains($0.clipIndex) }.count
        }
        guard borrowed(self) <= borrowed(before) else { return false }
        for scene in scenes {
            let places = clips.indices.filter { clips[$0].id == scene.id && !clips[$0].removed }
            guard places.count == 1 else { return false }
            clips[places[0]] = scene
        }
        let played = clips.indices.filter { !clips[$0].removed }
        for (position, index) in played.enumerated() {
            let next = position + 1 < played.count ? clips[played[position + 1]] : nil
            // A split member's transition is inside its own panel, never on the scene's edge.
            guard clips[index].isSceneClip || (next?.isSceneClip == true && clips[index].splitSectionID == nil),
                  clips[index].transitionAfter != "cut" else { continue }
            clips[index].transitionAfter = "cut"
            clips[index].transitionDurationS = nil
        }
        return true
    }
}

extension NativeEditorSession {
    static var sceneClipLockedReason: String {
        String(localized: "This scene plays as its own clip, so it keeps its whole length. You can move it. To take it out, use Undo or ask Kria.")
    }

    func isSceneClip(_ selection: EditorSelection?) -> Bool {
        sourceWindowSlot(for: selection)?.slot.isSceneClip == true
    }

    func isSceneClip(slotID: String?) -> Bool {
        slotID.map { id in document.clips.contains { $0.id == id && $0.isSceneClip } } ?? false
    }

    /// Why the cut after this clip cannot change: a scene comes next, and it starts with a hard cut.
    func transitionBlockedReason(for selection: EditorSelection?) -> String? {
        guard let slot = sourceWindowSlot(for: selection)?.slot, slot.splitSectionID == nil else { return nil }
        let played = document.clips.filter { !$0.removed }
        guard let index = played.firstIndex(where: { $0.id == slot.id }), index + 1 < played.count,
              played[index + 1].isSceneClip else { return nil }
        return String(localized: "A generated scene comes next, and it always starts with a hard cut.")
    }

    /// The timeline item of the scene clip the chat's Open names: a clip's item id is not its slot id.
    func sceneClipItem(slotID: String) -> EditorSelection? {
        timelineClips.first { $0.slotID == slotID && isSceneClip(slotID: slotID) }
            .map { EditorSelection(kind: .clip, id: $0.id.uuidString) }
    }
}

/// The clip strip of a selected scene: why it has no tools. One fixed-height row, like the tools it stands in for.
struct NativeSceneClipStrip: View {
    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: "lock.fill").font(.system(size: 12, weight: .semibold)).accessibilityHidden(true)
            Text("Generated scene: plays whole. You can move it. Undo or ask Kria to take it out.")
                .font(KriaFont.body(12)).lineLimit(2).minimumScaleFactor(0.7)
        }
        .foregroundStyle(KriaColor.mutedInk)
        .padding(.horizontal, 16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .frame(height: NativeEditorIslandMetrics.contextHeight)
        .nativeEditorIslandSurface()
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(NativeEditorSession.sceneClipLockedReason))
        .accessibilityIdentifier("native-editor-scene-clip-strip")
    }
}

/// The clip panel of a scene, when it was open on another clip as the scene was selected.
struct NativeSceneClipLock: View {
    var body: some View {
        Text(NativeEditorSession.sceneClipLockedReason)
            .font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityIdentifier("native-editor-scene-clip-locked")
    }
}
