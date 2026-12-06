import Foundation
import SwiftUI

/// A projection of the workspace's current request, never an independent work timer.
struct NativeEditorAIActivity: Equatable {
    let projectID: UUID
    let requestID: String
    let status: NativeEditorAIStatus

    static func current(projectID: UUID, isSending: Bool, sendingRequestID: String?,
                        isThinking: Bool, thinkingRequestID: String?) -> Self? {
        if isSending, let sendingRequestID {
            return Self(projectID: projectID, requestID: sendingRequestID, status: .sending)
        }
        if isThinking, let thinkingRequestID {
            return Self(projectID: projectID, requestID: thinkingRequestID, status: .thinking)
        }
        return nil
    }
}

enum NativeEditorAIStatus: Equatable {
    case sending, thinking, preparingPreview, rendering, syncing

    var title: String {
        switch self {
        case .sending: String(localized: "Sending your message…")
        case .thinking: String(localized: "Kria is working…")
        case .preparingPreview: String(localized: "Preparing preview…")
        case .rendering: String(localized: "Preparing your video…")
        case .syncing: String(localized: "Syncing your video…")
        }
    }

    static func current(projectID: UUID, conversation: NativeEditorAIActivity?,
                        refresh: NativeEditorRefreshSync = .idle,
                        preview: NativeSourcePreviewState = .ready,
                        previewIsUpdating: Bool = false,
                        render: DeviceRenderPresentation? = nil) -> Self? {
        if case .targetLost = refresh { return nil }
        if let conversation, conversation.projectID == projectID { return conversation.status }
        if previewIsUpdating, !preview.isFailure { return .preparingPreview }
        // The displayed job can be finished while a different, newer job is still being prepared.
        if refresh == .newVersionRendering { return .rendering }
        if let render {
            // Waiting, errors and cancellation already have their own actionable surface.
            guard render.waiting == nil else { return nil }
            switch render.phase {
            case .preparing, .rendering: return .rendering
            case .syncing: return .syncing
            case .localReady, .synced, .needsAttention, .cancelled, .superseded: return nil
            }
        }
        return nil
    }
}
