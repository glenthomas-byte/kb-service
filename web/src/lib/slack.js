// Slack threads as stored by the memory (one message per thread), read back into their parts.
// The stored text of a Slack thread: "[#channel] thread started <when> by @Name", "source: slack <id> / <ts>",
// then one "@Name: text" line per message (a message can run over several lines).
export function parseSlack(text) {
  const lines = text.split('\n')
  const head = /^\[#([^\]]+)\] thread started (.+?) by @(.+)$/.exec(lines[0] || '')
  const src = /^source: slack (\S+) \/ (\S+)/.exec(lines.find((l) => l.startsWith('source: slack')) || '')
  const posts = []
  for (const line of lines.slice(head ? 1 : 0)) {
    if (line.startsWith('source: slack')) continue
    const m = /^@([^:]{1,80}): ?(.*)$/.exec(line)
    if (m) posts.push({ who: m[1], text: m[2] })
    else if (posts.length) posts[posts.length - 1].text += '\n' + line
    else if (line.trim()) posts.push({ who: null, text: line })
  }
  for (const p of posts) p.text = p.text.trim()
  return { channel: head?.[1], started: head?.[2], by: head?.[3], channelId: src?.[1], ts: src?.[2], posts }
}
