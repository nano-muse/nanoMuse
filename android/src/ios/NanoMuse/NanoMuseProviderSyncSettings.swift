//
//  NanoMuseProviderSyncSettings.swift
//  nanoMuse
//
//  Data controls section for account-synced own-key API providers:
//  an independent toggle (AES-256-GCM encrypted at rest on nanoMuse Cloud),
//  synced count, and one-tap deletion of cloud copies while keeping each device's
//  local configuration intact. Android: ui/cloud/SyncProvidersCard.kt.
//

import SwiftUI

struct NanoMuseProviderSyncSection: View {
    @ObservedObject private var sync = NanoMuseProviderSync.shared
    @State private var on = true
    @State private var busy = false
    @State private var confirmOff = false
    @State private var confirmDelete = false
    @State private var message: String?

    private var signedIn: Bool { NanoMuseCloud.isSignedIn }

    var body: some View {
        if !(signedIn && sync.unsupported) {
            Section {
                Toggle(isOn: $on) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(AppLocalized("Sync API providers between my devices"))
                        if !signedIn {
                            Text(AppLocalized("Sign in to sync"))
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                        } else if sync.count > 0 {
                            Text(String(format: AppLocalized("%d API providers synced on nanoMuse Cloud."), sync.count))
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                        }
                    }
                }
                .disabled(!signedIn || busy)
                .onAppear { on = sync.enabled }
                .nmOnChange(of: on) { value in
                    guard signedIn, value != sync.enabled, !busy else { return }
                    if !value && sync.count > 0 {
                        confirmOff = true
                        return
                    }
                    performFlip(value)
                }
                .nmOnChange(of: sync.enabled) { next in
                    on = next
                }
            } footer: {
                VStack(alignment: .leading, spacing: 8) {
                    Text(AppLocalized("Your API provider endpoints, models and keys are encrypted at rest with AES-256-GCM on nanoMuse Cloud so every signed-in device shares them. Local loopback addresses and OAuth sign-ins stay on this device."))
                    if let message, !message.isEmpty {
                        Text(message)
                    }
                }
            }
            .confirmationDialog(AppLocalized("Sync API providers between my devices"), isPresented: $confirmOff, titleVisibility: .visible) {
                Button(AppLocalized("Turn off"), role: .destructive) {
                    performFlip(false)
                }
                Button(AppLocalized("Cancel"), role: .cancel) {
                    on = sync.enabled
                }
            } message: {
                Text(AppLocalized("Turning this off immediately deletes all synced API providers from nanoMuse Cloud. Providers configured on each device stay."))
            }
            .task {
                if signedIn {
                    await sync.refreshState()
                }
            }

            if signedIn && sync.count > 0 {
                Section {
                    Button(role: .destructive) {
                        confirmDelete = true
                    } label: {
                        Label(AppLocalized("Delete synced API providers"), systemImage: "trash")
                    }
                    .disabled(busy)
                    .confirmationDialog(AppLocalized("Delete synced API providers"), isPresented: $confirmDelete, titleVisibility: .visible) {
                        Button(AppLocalized("Delete"), role: .destructive) {
                            busy = true
                            Task { @MainActor in
                                defer { busy = false }
                                await sync.deleteSynced()
                                message = sync.lastError ?? AppLocalized("Synced API providers deleted.")
                            }
                        }
                        Button(AppLocalized("Cancel"), role: .cancel) {}
                    } message: {
                        Text(AppLocalized("The synced API providers and encrypted keys are removed from nanoMuse Cloud. Providers configured on your devices stay as they are."))
                    }
                } footer: {
                    Text(AppLocalized("Removes encrypted API provider copies from nanoMuse Cloud. Each device keeps what it already has; sync stays on."))
                }
            }
        }
    }

    private func performFlip(_ value: Bool) {
        busy = true
        Task { @MainActor in
            defer { busy = false }
            await sync.setEnabled(value)
            on = sync.enabled
            if let err = sync.lastError {
                message = err
            } else {
                message = value
                    ? AppLocalized("On. Your API providers are being synced.")
                    : AppLocalized("Off. Synced API providers have been deleted from nanoMuse Cloud.")
            }
        }
    }
}
