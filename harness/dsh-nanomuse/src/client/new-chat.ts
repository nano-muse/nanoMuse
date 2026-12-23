import type { ChatListState } from './MuseChats.tsx'

// The Harness considers a conversation blank until the first *local* turn.
// A blank session can already be the main chat or contain messages from a phone.
export interface ChatWorkspaces {
  phase: string
  items: readonly { workspaceId: string; path: string; sessionIds: readonly string[] }[]
}

export function chatWorkspace(workspaces: ChatWorkspaces, sessions: ChatListState, main?: string): string | undefined {
  if (workspaces.phase !== 'ready' || sessions.phase !== 'ready') return undefined
  const current = Object.values(sessions.byId).find((row) => (row.retainedBy.mainView ?? 0) > 0)?.id
  const target = current ?? main
  if (target) {
    const byId = workspaces.items.find((item) => item.sessionIds.includes(target))
    if (byId) return byId.workspaceId
    // A room can open a session by folder rather than by workspace id.
    const cwd = sessions.byId[target]?.cwd
    if (cwd) return workspaces.items.find((item) => item.path === cwd)?.workspaceId
    if (current) return undefined
  }
  // Once all chats are archived there is no current chat to look up.
  return workspaces.items.length === 1 ? workspaces.items[0]?.workspaceId : undefined
}

interface NewChat {
  begin(): AbortSignal
  create(): Promise<string>
  access(id: string): Promise<unknown>
  open(id: string): void
  error(err: unknown): void
}

/** A click on another chat also supersedes a pending create or access check. */
export function chatNavigation(actions: NewChat) {
  let pending: AbortSignal | undefined
  const navigate = async (target?: string): Promise<string | undefined> => {
    if (target === undefined && pending && !pending.aborted) return
    let navigation: AbortSignal | undefined
    try {
      // Resolve the workspace first: a click during startup must not cancel
      // the Harness's initial selection before it has a session to show.
      const destination = target ?? actions.create()
      navigation = actions.begin()
      if (target === undefined) pending = navigation
      const id = await destination
      if (navigation.aborted) return
      await actions.access(id)
      if (navigation.aborted) return
      actions.open(id)
      return id
    } catch (error) {
      if (!navigation?.aborted) actions.error(error)
    } finally {
      if (pending === navigation) pending = undefined
    }
  }
  return { start: () => navigate(), open: (id: string) => navigate(id) }
}

/** Read the Harness's per-session draft, without copying its text into the chat list. */
export function hasChatDraft(id: string): boolean {
  try {
    const saved = window.localStorage.getItem(`dsh.conversation.${id}`)
    if (!saved) return false
    const draft: unknown = JSON.parse(saved)?.draft
    return typeof draft === 'string' && draft.trim() !== ''
  } catch {
    return false
  }
}
