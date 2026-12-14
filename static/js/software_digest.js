import { Sha256 } from './social/sha256.js';

// Only one bounded slice lives in this worker. No whole-file ArrayBuffer on a classroom PC.
self.onmessage = async ({ data: { file, challenge } }) => {
    const digest = new Sha256();
    const proof = new Sha256().update(new TextEncoder().encode(challenge));
    const slice = 2 * 1024 * 1024;
    try {
        for (let offset = 0; offset < file.size; offset += slice) {
            const bytes = await file.slice(offset, offset + slice).arrayBuffer();
            digest.update(bytes);
            proof.update(bytes);
            self.postMessage({ progress: Math.floor((offset + bytes.byteLength) * 100 / file.size) });
        }
        self.postMessage({ digest: digest.hex(), proof: proof.hex(), challenge });
    } catch {
        self.postMessage({ error: '无法读取文件，请重新选择' });
    }
};
