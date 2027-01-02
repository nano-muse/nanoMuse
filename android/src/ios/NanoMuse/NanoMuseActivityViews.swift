import SwiftUI

/// Both choices appear only when the active relay supports them. The first is an account
/// switch, the second only allows this phone to publish its own goals.
struct NanoMuseActivityControls: View {
    @ObservedObject private var activity = NanoMuseActivitySync.shared

    var body: some View {
        if let data = activity.state {
            if data.feed.epoch != nil {
                Toggle(isOn: Binding(get: { data.feed.sharing }, set: { value in
                    Task { await activity.setFeed(value) }
                })) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(AppLocalized("Show the Feed on all my devices"))
                        Text(AppLocalized("Sync new text, including quiet results. Prepared cards stay here. Turning this off removes the shared copies."))
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                }
                .disabled(activity.busy)
            }
            if data.goals.enabled {
                Toggle(isOn: Binding(get: { data.goals.sharing }, set: { value in
                    Task { await activity.setGoalSharing(value) }
                })) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(AppLocalized("Share this device’s goals"))
                        Text(AppLocalized("Share current and future goals, steps and status. Only this device runs them."))
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                }
                .disabled(activity.busy)
            }
            if let problem = activity.problem {
                Text(problem).font(.footnote).foregroundStyle(.secondary)
            }
        }
    }
}

/// Remote entries are display-only, not Markdown, local posts, app links or chat context.
struct NanoMuseSharedFeedDay: View {
    typealias Ledger = NanoMuseActivityLedger
    let rows: [Ledger.Post]
    let scope: String
    @State private var deleting: Ledger.Source?

    var body: some View {
        let byDevice = Dictionary(grouping: rows, by: \.device)
        ForEach(byDevice.keys.sorted(), id: \.self) { device in
            if let posts = byDevice[device] {
                let name = posts.first?.deviceName ?? device
                Text(String(format: AppLocalized("From %@"), name))
                    .font(.subheadline.weight(.semibold)).foregroundStyle(.secondary)
                    .accessibilityAddTraits(.isHeader)
                ForEach(posts, id: \.source) { post in
                    postCard(post, origin: name)
                }
            }
        }
        .confirmationDialog(AppLocalized("Delete this post on all devices?"), isPresented: Binding(
            get: { deleting != nil }, set: { if !$0 { deleting = nil } }
        ), titleVisibility: .visible, presenting: deleting) { source in
            Button(AppLocalized("Delete"), role: .destructive) {
                NanoMuseActivitySync.shared.remove(source, scope: scope)
            }
            Button(AppLocalized("Cancel"), role: .cancel) {}
        }
    }

    private func postCard(_ post: Ledger.Post, origin: String) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 4) {
                    if let title = post.title, !title.isEmpty {
                        Text(verbatim: title).font(.headline)
                    }
                    Text(post.date, style: .time).font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Button(role: .destructive) { deleting = post.source } label: {
                    Image(systemName: "trash").frame(minWidth: 44, minHeight: 44)
                }
                .accessibilityLabel(Text(AppLocalized("Delete")))
                .accessibilityHint(Text(AppLocalized("Delete this post on all devices?")))
            }
            Text(verbatim: post.text ?? "").font(.body).textSelection(.enabled)
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NanoMuseTones.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Text(String(format: AppLocalized("From %@"), origin)))
    }
}

struct NanoMuseSharedGoalCard: View {
    typealias Goal = NanoMuseActivityLedger.Goal
    let goal: Goal
    @ObservedObject private var activity = NanoMuseActivitySync.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(verbatim: goal.title).font(.headline)
            Text(String(format: AppLocalized("From %@"), goal.deviceName ?? goal.device))
                .font(.footnote).foregroundStyle(.secondary)
            Text(Self.label(for: goal.status)).font(.caption).foregroundStyle(.secondary)
            if !goal.steps.isEmpty {
                DisclosureGroup(AppLocalized("Current plan")) {
                    Self.steps(goal.steps)
                }
            }
            if goal.pending, let target = activity.state?.review(for: goal) {
                Button(AppLocalized("Review proposed plan")) { activity.show(target) }
                    .buttonStyle(.borderedProminent).disabled(activity.busy)
            } else if goal.proposal != nil && !goal.decision.isEmpty {
                Text(AppLocalized("Decision sent. Waiting for the original device."))
                    .font(.footnote).foregroundStyle(.secondary)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NanoMuseTones.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .accessibilityElement(children: .contain)
    }

    private static func label(for status: String) -> String {
        switch status {
        case "done", "completed": return AppLocalized("Done")
        case "paused": return AppLocalized("Paused")
        case "pending", "todo": return AppLocalized("Waiting")
        case "active", "running", "in_progress": return AppLocalized("Active")
        default: return status
        }
    }

    static func steps(_ steps: [Goal.Step]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(steps.indices, id: \.self) { i in
                Text(verbatim: "\(i+1). \(steps[i].title) · \(label(for: steps[i].status))")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct NanoMusePlanReview: View {
    let target: NanoMuseActivityLedger.Review
    @ObservedObject private var activity = NanoMuseActivitySync.shared
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if let goal = activity.state?.pending(target), let plan = goal.proposal {
                        Text(verbatim: goal.title).font(.title2.bold())
                        Text(String(format: AppLocalized("From %@"), goal.deviceName ?? goal.device))
                            .font(.subheadline).foregroundStyle(.secondary)
                        if !goal.steps.isEmpty {
                            Text(AppLocalized("Current plan")).font(.headline).accessibilityAddTraits(.isHeader)
                            NanoMuseSharedGoalCard.steps(goal.steps)
                        }
                        Text(AppLocalized("Proposed plan")).font(.headline).accessibilityAddTraits(.isHeader)
                        Text(verbatim: plan.reason)
                        ForEach(plan.steps.indices, id: \.self) { index in
                            Text(verbatim: "\(index+1). \(plan.steps[index])")
                        }
                        if let problem = activity.problem { Text(problem).foregroundStyle(.secondary) }
                        Button(AppLocalized("Accept plan")) { Task { await activity.decide(target, accepting: true) } }
                            .buttonStyle(.borderedProminent).disabled(activity.busy)
                        Button(AppLocalized("Reject plan"), role: .destructive) { Task { await activity.decide(target, accepting: false) } }
                            .buttonStyle(.bordered).disabled(activity.busy)
                    } else {
                        Text(AppLocalized("This proposal is no longer pending. Check Goals for the latest plan."))
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding()
            }
            .navigationTitle(AppLocalized("Review proposed plan"))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(AppLocalized("Cancel")) { dismiss() }
                }
            }
        }
    }
}
