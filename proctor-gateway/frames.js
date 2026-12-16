import { zstdDecompressSync } from 'node:zlib';

// One append may be one frame. Magic bytes may also occur inside raw blocks.
export function decodeFrames(buffer, maxBytes = 64 * 1024 * 1024) {
  const parts = [];
  let pos = 0, total = 0;
  const partial = () => ({ text: Buffer.concat(parts).toString('utf8'), frames: parts.length, partial: true });
  while (pos < buffer.length) {
    const start = pos;
    if (pos + 5 > buffer.length) return partial();
    if (buffer.readUInt32LE(pos) !== 0xfd2fb528) throw Error('bad frame header');
    const flags = buffer[pos + 4];
    if (flags & 0x18) throw Error('reserved frame flags');
    const single = Boolean(flags & 32);
    pos += 5 + (single ? 0 : 1) + [0,1,2,4][flags & 3] + [single ? 1 : 0,2,4,8][flags >> 6];
    for (;;) {
      if (pos + 3 > buffer.length) return partial();
      const block = buffer.readUIntLE(pos, 3);
      const type = (block >> 1) & 3;
      if (type === 3) throw Error('reserved block');
      pos += 3 + (type === 1 ? 1 : block >> 3);
      if (block & 1) break;
    }
    if (flags & 4) pos += 4;
    if (pos > buffer.length) return partial();
    if (total >= maxBytes || parts.length >= 100000) throw Error('frame limit');
    const piece = zstdDecompressSync(buffer.subarray(start, pos), { maxOutputLength: maxBytes - total });
    parts.push(piece);
    total += piece.length;
  }
  return { text: Buffer.concat(parts).toString('utf8'), frames: parts.length, partial: false };
}
