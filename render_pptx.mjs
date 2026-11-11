import fs from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";

const { FileBlob, PresentationFile } = await import(pathToFileURL("C:/Users/qiaofuguo/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/@oai/artifact-tool/dist/artifact_tool.mjs").href);
const sourcePath = process.argv[2];
const outDir = process.argv[3];
const presentation = await PresentationFile.importPptx(await FileBlob.load(sourcePath));
await fs.mkdir(outDir, { recursive: true });
for (let i = 0; i < presentation.slides.items.length; i += 1) {
  const slide = presentation.slides.items[i];
  const preview = await slide.export({ format: "png", scale: 1 });
  await fs.writeFile(path.join(outDir, `slide-${i + 1}.png`), new Uint8Array(await preview.arrayBuffer()));
}
const montage = await presentation.export({ format: "webp", montage: true, scale: 0.5 });
await fs.writeFile(path.join(outDir, "montage.webp"), new Uint8Array(await montage.arrayBuffer()));
console.log(`rendered ${presentation.slides.items.length} slides`);
