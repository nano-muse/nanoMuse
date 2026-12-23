//
//  NanoMuseBackgroundSettings.swift
//  nanoMuse
//
//  Two settings pages Android has and the shell was missing:
//  "Background & notifications" (what the phone lets the agent do while the
//  app is away, with the way to the system switches) and "Hands" (what Hands
//  are, and why the switch is not on iPhone). Android: ui/settings/
//  BackgroundScreen.kt and HandsScreen.kt.
//

import SwiftUI
import UIKit
import UserNotifications

// MARK: - Background & notifications

struct NanoMuseBackgroundView: View {
    @State private var notifications: UNAuthorizationStatus = .notDetermined
    @State private var refresh: UIBackgroundRefreshStatus = .available
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        NanoMusePage(title: AppLocalized("Background & notifications")) {
            notificationsCard
            // What the phone really posts (NanoMuseScheduler, NanoMuseHub.notify): a routine's
            // reminder, and a note another device sent; a routine never runs in the background.
            NanoMuseCaption(text: AppLocalized("A notification is how the agent gets your attention: a routine came due and waits for you to open the app, or another of your devices sent a note through the hub."))
            backgroundCard
            NanoMuseCaption(text: AppLocalized("iOS pauses apps that are not on screen. With Background App Refresh on, iOS can wake the app for a moment around a routine's due time to post the reminder; the routine itself still waits for you to open the app."))
            devicesCard
            NanoMuseCaption(text: AppLocalized("Long tasks are better placed on a computer that stays on. Your computers run them in full and send the result here."))
        }
        .task { await read() }
        .nmOnChange(of: scenePhase) { phase in
            // Back from the system Settings: the switches may have moved.
            if phase == .active { Task { @MainActor in await read() } }
        }
    }

    // MARK: Notifications

    private var notificationsCard: some View {
        NanoMuseCard {
            switch notifications {
            case .authorized, .provisional, .ephemeral:
                NanoMuseRowLabel(title: AppLocalized("Notifications"), value: AppLocalized("Allowed"), chevron: false)
            case .notDetermined:
                NanoMuseActionRow(title: AppLocalized("Notifications"), value: AppLocalized("Not asked yet")) {
                    requestNotifications()
                }
            case .denied:
                NanoMuseActionRow(title: AppLocalized("Notifications"), value: AppLocalized("Off")) {
                    openSystemSettings()
                }
            @unknown default:
                NanoMuseRowLabel(title: AppLocalized("Notifications"), value: "…", chevron: false)
            }
            if notifications == .denied {
                NanoMuseRowDivider()
                NanoMuseActionRow(title: AppLocalized("Open Settings"), titleColor: NanoMuseTones.action, chevron: false) {
                    openSystemSettings()
                }
            }
        }
    }

    // MARK: Background refresh

    private var backgroundCard: some View {
        NanoMuseCard {
            switch refresh {
            case .available:
                NanoMuseRowLabel(title: AppLocalized("Background App Refresh"), value: AppLocalized("On"), chevron: false)
            case .denied:
                NanoMuseActionRow(title: AppLocalized("Background App Refresh"), value: AppLocalized("Off")) {
                    openSystemSettings()
                }
            case .restricted:
                NanoMuseRowLabel(title: AppLocalized("Background App Refresh"), value: AppLocalized("Restricted"), chevron: false)
            @unknown default:
                NanoMuseRowLabel(title: AppLocalized("Background App Refresh"), value: "…", chevron: false)
            }
            if refresh == .denied {
                NanoMuseRowDivider()
                NanoMuseActionRow(title: AppLocalized("Open Settings"), titleColor: NanoMuseTones.action, chevron: false) {
                    openSystemSettings()
                }
            }
        }
    }

    private var devicesCard: some View {
        NanoMuseCard {
            NanoMuseLinkRow(title: AppLocalized("Computers")) { NanoMuseComputersView() }
        }
    }

    // MARK: State

    @MainActor
    private func read() async {
        refresh = UIApplication.shared.backgroundRefreshStatus
        notifications = await UNUserNotificationCenter.current().notificationSettings().authorizationStatus
    }

    private func requestNotifications() {
        Task { @MainActor in
            _ = try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge])
            await read()
        }
    }

    private func openSystemSettings() {
        guard let url = URL(string: UIApplication.openSettingsURLString) else { return }
        openURL(url)
    }
}

// MARK: - Hands

struct NanoMuseHandsView: View {
    @ObservedObject private var iosHands = NanoMuseIOSHands.shared
    @State private var testing = false

    var body: some View {
        NanoMusePage(title: AppLocalized("Hands")) {
            NanoMuseCard {
                paragraph(AppLocalized("Hands are the agent's way of operating a device itself: tapping through apps, filling forms, reading what is on screen. On Android and on your computers the agent can take the controls when you let it."))
            }
            NanoMuseCard {
                Toggle(isOn: $iosHands.isEnabled) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(AppLocalized("iPhone Hands (Experimental)"))
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(.primary)
                        Text(AppLocalized("Operate other apps on this iPhone through a local WebDriverAgent runner"))
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                NanoMuseRowDivider()
                VStack(alignment: .leading, spacing: 6) {
                    Text(AppLocalized("WebDriverAgent endpoint"))
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                    TextField(NanoMuseIOSHands.defaultEndpoint, text: $iosHands.endpoint)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled(true)
                        .keyboardType(.URL)
                        .font(.subheadline.monospaced())
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                NanoMuseRowDivider()
                HStack(spacing: 12) {
                    Button {
                        guard !testing else { return }
                        testing = true
                        Task { @MainActor in
                            _ = await iosHands.probe()
                            testing = false
                        }
                    } label: {
                        HStack(spacing: 6) {
                            if testing {
                                ProgressView().controlSize(.small)
                            }
                            Text(testing ? AppLocalized("Checking connection") : AppLocalized("Test connection"))
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(NanoMuseTones.action)
                        }
                    }
                    .buttonStyle(.plain)
                    Spacer()
                    if let probe = iosHands.lastProbe {
                        Text(probe.reachable ? AppLocalized("Connected") : AppLocalized("Unreachable"))
                            .font(.footnote.weight(.medium))
                            .foregroundStyle(probe.reachable ? Color.green : Color.orange)
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                if let probe = iosHands.lastProbe {
                    NanoMuseRowDivider()
                    Text(probe.detail)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 10)
                }
            }
            NanoMuseCaption(text: AppLocalized("Requires Developer Mode, Automation Mode, a local loopback VPN routing 10.7.0.1 (such as LocalDevVPN), and WebDriverAgent started once over USB. Payment, checkout, and delete actions always ask for your confirmation."))
            NanoMuseCard {
                NanoMuseLinkRow(title: AppLocalized("Hands on your computers")) { NanoMuseComputersView() }
            }
            NanoMuseCaption(text: AppLocalized("A computer with nanoMuse Desktop can operate its own apps, terminal and browser. Ask from here and the result comes back to this chat."))
        }
    }

    private func paragraph(_ text: String) -> some View {
        Text(text)
            .font(.subheadline)
            .foregroundStyle(.primary)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 16)
            .padding(.vertical, 14)
    }
}
