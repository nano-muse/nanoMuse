//
//  NanoMuseDataControls.swift
//  nanoMuse
//
//  Data controls for a nanoMuse Cloud account: what the relay holds of the account's chats
//  (the record, relay 0.29), whether their text also joins the training set for the
//  community's model, how many turns are kept, and one delete for all of it.
//  Android: ui/cloud/DataControlsScreen.kt.
//

import SwiftUI

struct NanoMuseDataControlsView: View {
    @State private var info: NanoMuseRelayMedia.Contribute?
    @State private var on = false
    @State private var loading = false
    @State private var busy = false
    @State private var message: String?
    @State private var confirmTurnOff = false
    @State private var confirmDelete = false
    @Environment(\.openURL) private var openURL

    var body: some View {
        Form {
            // C7: the conversations shared between the account's devices (NanoMuseSyncSettings.swift).
            NanoMuseSyncSection()
            // Own-key API providers synced across devices (NanoMuseProviderSyncSettings.swift).
            NanoMuseProviderSyncSection()
            if !NanoMuseCloud.isSignedIn {
                Section {
                    Text(AppLocalized("Sign in to nanoMuse Cloud to use it."))
                        .foregroundStyle(.secondary)
                }
            } else {
                Section {
                    Toggle(isOn: $on) {
                        Text(AppLocalized("Help improve nanoMuse"))
                    }
                    .disabled(busy || loading || info == nil)
                    .nmOnChange(of: on) { value in
                        guard let info, value != info.on, !busy else { return }
                        if !value {
                            on = true
                            confirmTurnOff = true
                        } else {
                            set(true)
                        }
                    }
                } footer: {
                    Text(AppLocalized("When on, your activity may be used to help improve nanoMuse's product experience and service quality. You can turn this off or delete saved records at any time."))
                }

                if let info, !info.privacyURL.isEmpty, let url = URL(string: info.privacyURL) {
                    Section {
                        Button {
                            openURL(url)
                        } label: {
                            Label(AppLocalized("Privacy policy"), systemImage: "doc.text")
                        }
                    }
                }

                Section {
                    Button(role: .destructive) {
                        confirmDelete = true
                    } label: {
                        Label(AppLocalized("Delete saved records"), systemImage: "trash")
                    }
                    .disabled(busy || loading)
                } footer: {
                    Text(AppLocalized("Removes saved records for this account from the server."))
                }

                if let message {
                    Section {
                        Text(message).font(.footnote).foregroundStyle(.secondary)
                    }
                }
            }
        }
        .navigationTitle(AppLocalized("Data controls"))
        .navigationBarTitleDisplayMode(.inline)
        .overlay {
            if loading && info == nil {
                ProgressView()
            }
        }
        .alert(AppLocalized("Turn off \"Help improve nanoMuse\"?"), isPresented: $confirmTurnOff) {
            Button(AppLocalized("Turn off"), role: .destructive) { set(false) }
            Button(AppLocalized("Keep on"), role: .cancel) {}
        } message: {
            Text(AppLocalized("Turning this off switches your account from unlimited allowance to the standard limited free allowance. You can turn it back on at any time. Turn it off anyway?"))
        }
        .confirmationDialog(AppLocalized("Delete saved records"), isPresented: $confirmDelete, titleVisibility: .visible) {
            Button(AppLocalized("Delete"), role: .destructive) { deleteSamples() }
            Button(AppLocalized("Cancel"), role: .cancel) {}
        } message: {
            Text(AppLocalized("Your saved records will be removed from the server. This cannot be undone."))
        }
        .task { await load() }
    }

    private func load() async {
        guard NanoMuseCloud.isSignedIn else { return }
        loading = true
        defer { loading = false }
        do {
            let c = try await NanoMuseRelayMedia.contribute()
            info = c
            on = c.on
        } catch {
            message = NanoMuseCloud.describe(error)
        }
    }

    private func set(_ value: Bool) {
        busy = true
        Task { @MainActor in
            defer { busy = false }
            do {
                let c = try await NanoMuseRelayMedia.setContribute(value)
                info = c
                on = c.on
                _ = try? await NanoMuseCloud.refresh()
                message = c.on ? AppLocalized("On. Turn it off here at any time.") : AppLocalized("Off.")
            } catch {
                on = info?.on ?? false
                message = NanoMuseCloud.describe(error)
            }
        }
    }

    private func deleteSamples() {
        busy = true
        Task { @MainActor in
            defer { busy = false }
            do {
                _ = try await NanoMuseRelayMedia.deleteSamples()
                message = AppLocalized("Saved records deleted.")
                if var c = info {
                    c.samples = 0
                    if var r = c.record {
                        r.turns = 0
                        r.own = 0
                        r.files = 0
                        r.mediaBytes = 0
                        c.record = r
                    }
                    info = c
                }
            } catch {
                message = NanoMuseCloud.describe(error)
            }
        }
    }
}
