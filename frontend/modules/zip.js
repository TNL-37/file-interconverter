// Pure-JS reader for manifest.json inside /convert-batch ZIP archives.
export async function extractManifestFromZip(blob) {
  try {
    const bytes = new Uint8Array(await blob.arrayBuffer());
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    let eocdOffset = -1;
    const minSearch = Math.max(0, bytes.length - 65558);
    for (let i = bytes.length - 22; i >= minSearch; i -= 1) {
      if (view.getUint32(i, true) === 0x06054b50) {
        eocdOffset = i;
        break;
      }
    }
    if (eocdOffset === -1) return null;

    const totalEntries = view.getUint16(eocdOffset + 10, true);
    const cdOffset = view.getUint32(eocdOffset + 16, true);
    const decoder = new TextDecoder("utf-8");

    let pos = cdOffset;
    for (let i = 0; i < totalEntries && pos + 46 <= bytes.length; i += 1) {
      if (view.getUint32(pos, true) !== 0x02014b50) break;
      const method = view.getUint16(pos + 10, true);
      const compSize = view.getUint32(pos + 20, true);
      const nameLen = view.getUint16(pos + 28, true);
      const extraLen = view.getUint16(pos + 30, true);
      const commentLen = view.getUint16(pos + 32, true);
      const localOffset = view.getUint32(pos + 42, true);
      const name = decoder.decode(bytes.subarray(pos + 46, pos + 46 + nameLen));
      pos += 46 + nameLen + extraLen + commentLen;

      if (name !== "manifest.json") continue;
      if (localOffset + 30 > bytes.length || view.getUint32(localOffset, true) !== 0x04034b50) {
        return null;
      }
      const lhNameLen = view.getUint16(localOffset + 26, true);
      const lhExtraLen = view.getUint16(localOffset + 28, true);
      const dataStart = localOffset + 30 + lhNameLen + lhExtraLen;
      const compSlice = bytes.subarray(dataStart, dataStart + compSize);

      if (method === 0) {
        return JSON.parse(decoder.decode(compSlice));
      }
      if (method === 8 && typeof DecompressionStream === "function") {
        const stream = new Blob([compSlice])
          .stream()
          .pipeThrough(new DecompressionStream("deflate-raw"));
        const text = await new Response(stream).text();
        return JSON.parse(text);
      }
      return null;
    }
    return null;
  } catch {
    return null;
  }
}
