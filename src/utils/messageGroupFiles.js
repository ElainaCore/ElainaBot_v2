// QQ 的群文件链接通常没有扩展名，文件格式应从 filename 或 fname 判断。
function fileUrl(value) {
  if (typeof value !== 'string' || value.length > 8192 || !/^https?:\/\/[^\s<>\\]+$/i.test(value)) return null
  try {
    const url = new URL(value.replace(/&amp;/gi, '&'))
    if (url.username || url.password || url.port) return null
    if (!['multimedia.nt.qq.com.cn', 'qqbot.ugcimg.cn'].includes(url.hostname) &&
        !/\.(qq\.com|qpic\.cn|myqcloud\.com|gtimg\.cn)$/.test(url.hostname)) return null
    url.protocol = 'https:'
    return url
  } catch {
    return null
  }
}

function fileSize(bytes) {
  if (bytes === null) return '大小未知'
  let value = Number(bytes), unit = 0
  while (value >= 1024 && unit < 4) {
    value /= 1024
    unit++
  }
  return unit ? value.toFixed(2) + ' ' + ['B', 'KB', 'MB', 'GB', 'TB'][unit] : value + ' B'
}

function attachments(message) {
  if (Array.isArray(message.group_files) && message.group_files.length) return message.group_files
  const raw = message.raw_message
  if (!raw) return []
  try {
    const data = typeof raw === 'string' ? JSON.parse(raw) : raw
    const files = (data?.d || data)?.attachments
    return Array.isArray(files) ? files : []
  } catch {
    return []
  }
}

export function messageGroupFiles(message, groupId) {
  if (!groupId || message.is_self || message.recalled) return []
  return attachments(message).filter(file => /^file$/i.test(file?.content_type)).map((file, index) => {
    const url = fileUrl(file.url)
    const name = (typeof file.filename === 'string' && file.filename.trim()) || url?.searchParams.get('fname') || '未命名文件'
    const filename = name.replace(/[\\/:*?"<>|\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g, '_')
    const bytes = /^\d+$/.test(file.size) && Number.isSafeInteger(+file.size) ? +file.size : null
    const suffix = filename.match(/\.[a-z0-9]{1,10}$/i)?.[0] || ''
    const kind = /^\.(mp4|m4v|mov|webm|3gp|mkv|avi)$/i.test(suffix) ? 'video'
      : /^\.(mp3|wav|wave|m4a|aac|flac|ogg|oga|opus|weba|amr|wma|aiff?)$/i.test(suffix) ? 'audio'
      : /^\.(png|jpe?g|gif|webp|bmp|avif|heic|heif)$/i.test(suffix) ? 'image' : 'file'
    // 下载接口从当前会话的消息记录定位附件，签名链接不放入面板请求参数。
    const query = new URLSearchParams({
      appid: message.appid, group_id: groupId, date: message.date || message.timestamp?.slice(0, 10), index
    })
    if (/^\d+$/.test(message.id)) query.set('id', message.id)
    else query.set('message_id', message.message_id)
    return {
      filename, stem: filename.slice(0, filename.length - suffix.length), suffix,
      kind, bytes, size: fileSize(bytes), src: url?.href || '',
      download: url ? '/api/message/group-file?' + query : ''
    }
  })
}
