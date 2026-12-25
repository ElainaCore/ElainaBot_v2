export function userAvatarUrl(appid, userId) {
  if (!appid || !userId) return ''
  return `https://q.qlogo.cn/qqapp/${encodeURIComponent(appid)}/${encodeURIComponent(userId)}/0`
}

export function qqAvatar(qq) {
  return `https://q1.qlogo.cn/g?b=qq&nk=${encodeURIComponent(qq)}&s=100`
}

export function groupQqAvatar(qq) {
  return `https://p.qlogo.cn/gh/${encodeURIComponent(qq)}/${encodeURIComponent(qq)}/100/`
}
