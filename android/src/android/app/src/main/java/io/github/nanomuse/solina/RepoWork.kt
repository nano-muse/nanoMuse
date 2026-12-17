package io.github.nanomuse.solina

/**
 * GitHub and repo speed (item 12): the fast route is the API first, a shallow or
 * partial clone only when files must be edited, parallel independent steps, light
 * context, and one blanket approval for a repo-work session. These builders keep the
 * commands exact and testable; the prompt tells the model to prefer them.
 */
object RepoWork {

    /** owner/name from a GitHub URL or an owner/name pair, else null. */
    fun parseRepo(input: String): Pair<String, String>? {
        val trimmed = input.trim().removeSuffix(".git").trimEnd('/')
        val path = trimmed
            .removePrefix("https://github.com/")
            .removePrefix("http://github.com/")
            .removePrefix("git@github.com:")
        val parts = path.split("/")
        if (parts.size != 2) return null
        val (owner, name) = parts
        val valid = Regex("""[A-Za-z0-9_.-]+""")
        if (!valid.matches(owner) || !valid.matches(name)) return null
        return owner to name
    }

    /** Shallow, single-branch, blob-filtered clone: the fastest useful clone on a phone. */
    fun shallowCloneCommand(owner: String, name: String, branch: String? = null): String {
        val branchPart = branch?.let { " --branch $it" } ?: ""
        return "git clone --depth 1 --single-branch$branchPart " +
            "--filter=blob:none https://github.com/$owner/$name.git"
    }

    /** API-first inspection commands that avoid a clone entirely. */
    fun inspectCommands(owner: String, name: String): List<String> = listOf(
        "gh api repos/$owner/$name --jq '{branch:.default_branch, pushed:.pushed_at}'",
        "gh api repos/$owner/$name/git/trees/HEAD?recursive=1 --jq '.tree[].path'",
        "gh pr list --repo $owner/$name --limit 20",
        "gh run list --repo $owner/$name --limit 10",
    )

    enum class ModelTier { FAST, STRONG }

    /**
     * Automatic model choice: simple work goes to the fast model, complex coding and
     * planning to the strong one. Deep thinking only when the task needs it.
     */
    fun tierFor(task: String): ModelTier {
        val lower = task.lowercase()
        val strongWords = listOf(
            "refactor", "architecture", "debug", "fix the build", "implement",
            "بازطراحی", "رفع اشکال", "پیاده‌سازی", "معماری",
        )
        return if (strongWords.any { it in lower } || task.length > 600) {
            ModelTier.STRONG
        } else {
            ModelTier.FAST
        }
    }
}
