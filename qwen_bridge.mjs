// Dedicated local GGUF worker. PCM only travels over the parent process pipe.
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";
import { performance } from "node:perf_hooks";

const send = (payload) => process.stdout.write(JSON.stringify(payload) + "\n");
let model, session;
try {
  const api = await import(pathToFileURL(process.argv[2]).href);
  // A busy discrete GPU evicts the weights to system memory and queues every token.
  // The integrated one is slower on paper but idle while a game, OBS or a render runs.
  const vulkan = api.getAvailableBackends().filter(b => b.kind === "vulkan");
  const gpu = vulkan.find(b => b.deviceType === "igpu") ?? vulkan.find(b => b.deviceType === "gpu");
  const options = gpu && process.env.POINTCUE_CPU !== "1" ? {device: gpu} : {backend: "cpu"};
  model = await api.TranscribeModel.load(process.argv[3], options);
  session = model.createSession({nThreads: 6});
  send({ready: true, device: options.device?.description ?? "cpu"});
  // The first run compiles shaders, about 20 s after a driver update. Pay for it now.
  await session.run(new Float32Array(16000), {language: "zh", timestamps: "none"}).catch(() => {});
  for await (const line of createInterface({input: process.stdin, crlfDelay: Infinity})) {
    try {
      const buf = Buffer.from(line, "base64");
      const pcm = new Float32Array(buf.buffer, buf.byteOffset, buf.byteLength / 4);
      const start = performance.now();
      const result = await session.run(pcm, {language: "zh", timestamps: "none"});
      send({text: result.text, ms: Math.round(performance.now() - start)});
    } catch (error) {
      send({error: String(error)});
    }
  }
} catch (error) {
  send({error: String(error)});
} finally {
  session?.dispose();
  model?.dispose();
}
