import { pathToFileURL } from "node:url";
const { FileBlob, PresentationFile } = await import(pathToFileURL("C:/Users/qiaofuguo/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/@oai/artifact-tool/dist/artifact_tool.mjs").href);

const sourcePath = process.argv[2];
const presentation = await PresentationFile.importPptx(await FileBlob.load(sourcePath));
const snapshot = await presentation.inspect({
  kind: "slide,notes,textbox,shape,image,layout",
  maxChars: 30000,
});
console.log(snapshot.ndjson);
