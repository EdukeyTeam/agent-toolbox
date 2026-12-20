# Delegating research to other agents

Bulk searching, opening many pages and downloading photos can go to a subagent or another CLI agent, to save your own context and quota. You stay responsible for what reaches the user. A good brief prevents most mistakes; checking the result catches the rest.

## Write the brief

A delegate knows only what the brief says. Give it:

- **The goal and the user's situation** in two or three sentences: what they compare and why, so the delegate can judge relevance.
- **What "comparable" means.** Results only help when they match on the setting that matters: the same magnification, focal length, resolution or size. Name it, and ask for that value on every item.
- **The tools it really has, and which work.** A delegate without a shell cannot download or open a browser. Many forums refuse a plain web fetch but open in the research window: give delegates with a shell the exact command, `node "<skill-dir>/scripts/shops.mjs" details "<url>"`, which returns the page's `text`, `images` and `links`. Name blocked sites and the route that works for them.
- **Separate finding from opening.** An agent that only searches should report candidate pages, with the search snippet as evidence and `opened: false`. An agent that opens pages confirms them. Do not tell a search-only agent to report only pages it opened: it will drop every forum that refuses it.
- **Rules for links:** final URLs only, never a search engine's redirect link; never invent a URL; a direct image address only when it appears in the page.
- **An output file with a fixed schema**, written early and rewritten as it goes, so an interrupted run leaves its results. For long jobs, a pool file of every kept item.
- **Facts versus claims.** Snippets, titles and descriptions are leads. Ask the delegate to mark what it did not see on the page itself as UNCONFIRMED.
- **For images:** the delegate looks at each one and confirms the object, the item and the setting; drops icons, avatars, adverts and wrong objects; and keeps downloads in their own folder, opened only with an image library.
- **What must not happen:** no logins, posts, messages, votes, purchases; no closing the user's tabs; a pace for each site.
- **When to stop.** "Keep going until every cell has an example or the sources are exhausted" works better than a count. Name the cells.

## Run it

- Check that the model and the tools you name are available on that machine before you launch. A missing model ends the run at once.
- Mind each agent's usage limits. A run that hits a limit should leave its pool file, and resume later from it rather than starting over.
- Detect the end from the process, or from a marker that only the wrapper script writes after the agent exits. Never search the log for a word the agent itself may print, such as a marker it read in a file.
- Run independent searches in parallel; give an agent that harvests another's results a way to know when that one has finished.

## Check the result before the user sees it

- Open or request every link you pass on. Resolve redirects, and check video titles against the platform.
- Spot-check images against their captions, and read the delegate's list of what it dropped and why.
- Mark what you could not confirm, and say so to the user.
- Record what went wrong in `learnings.md`, and improve the brief next time.
