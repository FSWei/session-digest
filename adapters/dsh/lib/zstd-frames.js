/**
 * zstd-frames.js — zstd 多帧拆分，无第三方依赖（ESM）。
 *
 * DSH 的 session.vN.jsonl.zstd 是「头部帧 + 每个 durable append 批一帧」的标准
 * 多帧拼接（@deepseek-ai/dsh-session-persistence-jsonl README「Physical encoding」）。
 * 单次解压的跨版本行为不一致：Node 22.15 只解第一帧，Node 26 实测解码全部拼接帧；
 * 所以要跨版本一致，仍必须先切帧、再逐帧解压（不能依赖单次解压的版本行为）。
 *
 * 拆帧不需要解压：走 zstd 帧头 + block 头即可算出每帧压缩长度。
 *   magic  = 28 B5 2F FD
 *   fhd    = 1 字节：FCS_Flag=bit6-7, Single_Segment=bit5, Reserved=bit3,
 *            Checksum=bit2, DID_Flag=bit0-1
 *   block header = 3 字节小端：bit0=last, bit1-2=type(0 raw/1 RLE/2 compressed)
 *                              其余 21 位=size
 *   raw / compressed block 的 size 是该 block 在压缩流里的字节数；RLE payload 固定 1 字节
 */

export const MAGIC = Buffer.from([0x28, 0xb5, 0x2f, 0xfd]);

/** 返回从 start 开始的帧长度；解析不了返回 -1。 */
export function frameLength(buf, start) {
  if (start + 4 > buf.length) return -1;
  if (!buf.subarray(start, start + 4).equals(MAGIC)) return -1;
  let p = start + 4;
  if (p >= buf.length) return -1;
  const fhd = buf[p];
  p += 1;
  const fcsFlag = (fhd >> 6) & 0x3;
  const singleSegment = ((fhd >> 5) & 0x1) === 1;
  const reserved = (fhd >> 3) & 0x1;
  const checksum = ((fhd >> 2) & 0x1) === 1;
  const didFlag = fhd & 0x3;
  if (reserved !== 0) return -1;
  if (!singleSegment) p += 1; // Window_Descriptor
  if (didFlag === 1) p += 1;
  else if (didFlag === 2) p += 2;
  else if (didFlag === 3) p += 4;
  if (fcsFlag === 0) {
    if (singleSegment) p += 1;
  } else if (fcsFlag === 1) p += 2;
  else if (fcsFlag === 2) p += 4;
  else p += 8;

  for (;;) {
    if (p + 3 > buf.length) return -1;
    const h = buf[p] | (buf[p + 1] << 8) | (buf[p + 2] << 16);
    p += 3;
    const last = (h & 0x1) === 1;
    const type = (h >> 1) & 0x3;
    const size = h >>> 3;
    if (type === 3) return -1; // reserved block type
    if (type === 1) p += 1; // RLE：payload 1 字节，size 是解压后大小
    else p += size;
    if (p > buf.length) return -1;
    if (last) break;
  }
  if (checksum) p += 4;
  return p - start;
}

/** 把多帧 buffer 切成帧数组；解析失败的那一段原样带出（ok:false）。 */
export function splitFrames(buf) {
  const frames = [];
  let p = 0;
  while (p < buf.length) {
    if (buf[p] === 0) {
      p += 1; // 帧间可能的填充 0
      continue;
    }
    const len = frameLength(buf, p);
    if (len <= 0) {
      frames.push({ ok: false, start: p, buf: buf.subarray(p) });
      break;
    }
    frames.push({ ok: true, start: p, buf: buf.subarray(p, p + len) });
    p += len;
  }
  return frames;
}
