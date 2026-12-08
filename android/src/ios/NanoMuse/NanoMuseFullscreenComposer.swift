//
//  NanoMuseFullscreenComposer.swift
//  nanoMuse
//
//  Full-screen draft editor opened from the composer pill when writing a
//  multi-line or long prompt. Shares the live draft binding with AIChatView
//  so collapsing never loses text.
//

import SwiftUI

struct NanoMuseFullscreenComposerView: View {
    @Binding var text: String
    var isProcessing: Bool
    var canSend: Bool
    var canEnqueue: Bool
    var onSend: () -> Void
    var onEnqueue: () -> Void

    @Environment(\.dismiss) private var dismiss
    @Environment(\.colorScheme) private var scheme
    @FocusState private var editorFocused: Bool

    private var actionEnabled: Bool {
        isProcessing ? canEnqueue : canSend
    }

    var body: some View {
        NavigationStack {
            ZStack(alignment: .topLeading) {
                ChatColors.background.ignoresSafeArea()

                TextEditor(text: $text)
                    .font(.body)
                    .foregroundStyle(Color.primary)
                    .scrollContentBackground(.hidden)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .focused($editorFocused)

                if text.isEmpty {
                    Text(AppLocalized("Message"))
                        .font(.body)
                        .foregroundStyle(Color.primary.opacity(0.35))
                        .padding(.horizontal, 20)
                        .padding(.vertical, 16)
                        .allowsHitTesting(false)
                }
            }
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        dismiss()
                    } label: {
                        Image(systemName: "arrow.down.right.and.arrow.up.left")
                            .font(.system(size: 15, weight: .medium))
                    }
                    .accessibilityLabel(Text(AppLocalized("Collapse editor")))
                }
                ToolbarItem(placement: .principal) {
                    if !text.isEmpty {
                        Text("\(text.count)")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        if isProcessing && canEnqueue {
                            onEnqueue()
                            dismiss()
                        } else if canSend {
                            onSend()
                            dismiss()
                        }
                    } label: {
                        ZStack {
                            Circle()
                                .fill(actionEnabled ? NanoMuseTones.ink : NanoMuseTones.ink.opacity(scheme == .dark ? 0.15 : 0.08))
                            Image(systemName: "arrow.up")
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(actionEnabled ? NanoMuseTones.onInk : Color.primary.opacity(0.4))
                        }
                        .frame(width: 30, height: 30)
                    }
                    .buttonStyle(.plain)
                    .disabled(!actionEnabled)
                    .accessibilityLabel(Text(isProcessing ? AppLocalized("Add to queue") : AppLocalized("Send")))
                }
            }
            .onAppear {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) {
                    editorFocused = true
                }
            }
        }
    }
}
