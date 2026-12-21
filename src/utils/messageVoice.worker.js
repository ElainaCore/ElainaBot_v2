import { decode, isSilk } from 'silk-wasm'

// 解码器输出单声道 PCM16，补上 WAV 文件头供原生播放器使用。
function wav(pcm, rate) {
  const header = new DataView(new ArrayBuffer(44))
  header.setUint32(0, 0x52494646) // RIFF
  header.setUint32(4, 36 + pcm.byteLength, true)
  header.setUint32(8, 0x57415645) // WAVE
  header.setUint32(12, 0x666d7420) // fmt
  header.setUint32(16, 16, true)
  header.setUint16(20, 1, true)
  header.setUint16(22, 1, true)
  header.setUint32(24, rate, true)
  header.setUint32(28, rate * 2, true)
  header.setUint16(32, 2, true)
  header.setUint16(34, 16, true)
  header.setUint32(36, 0x64617461) // data
  header.setUint32(40, pcm.byteLength, true)
  return new Blob([header, pcm], { type: 'audio/wav' })
}

self.onmessage = async ({ data: src }) => {
  try {
    const response = await fetch(src, { mode: 'same-origin', redirect: 'error' })
    if (!response.ok) throw new Error()
    const bytes = await response.arrayBuffer()
    // 旧面板也会把未转码的 WAV、MP3 等缓存成 .silk。
    if (!isSilk(bytes)) return self.postMessage(new Blob([bytes]))
    const { data } = await decode(bytes, 24000)
    self.postMessage(wav(data, 24000))
  } catch {
    self.postMessage(null)
  }
}
