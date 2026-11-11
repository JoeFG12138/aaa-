import fs from "node:fs/promises";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const JSZip = require("jszip");

const inputPath = "C:/Users/qiaofuguo/Desktop/10.12.pptx";
const outputPath = "D:/AAA课题/10.12_无逐讲稿.pptx";

const source = await fs.readFile(inputPath);
const zip = await JSZip.loadAsync(source);

const relNs = "http://schemas.openxmlformats.org/package/2006/relationships";
const notesRelType = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide";
const notesMasterRelType = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster";

function removeRelationships(xml, type) {
  const escaped = type.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return xml.replace(new RegExp(`<Relationship\\b[^>]*\\bType="${escaped}"[^>]*/>`, "g"), "");
}

function removeXmlElement(xml, tagName) {
  return xml.replace(new RegExp(`<${tagName}\\b[^>]*>.*?</${tagName}>`, "gs"), "");
}

const presentationPath = "ppt/presentation.xml";
let presentationXml = await zip.file(presentationPath).async("string");
presentationXml = removeXmlElement(presentationXml, "p:notesMasterIdLst");
presentationXml = presentationXml.replace(/<p:notesSz\b[^>]*\/>/, "");
zip.file(presentationPath, presentationXml);

const presentationRelsPath = "ppt/_rels/presentation.xml.rels";
let presentationRels = await zip.file(presentationRelsPath).async("string");
presentationRels = removeRelationships(presentationRels, notesMasterRelType);
zip.file(presentationRelsPath, presentationRels);

for (let i = 1; i <= 8; i += 1) {
  const relPath = `ppt/slides/_rels/slide${i}.xml.rels`;
  let relXml = await zip.file(relPath).async("string");
  relXml = removeRelationships(relXml, notesRelType);
  zip.file(relPath, relXml);
  zip.remove(`ppt/notesSlides/notesSlide${i}.xml`);
  zip.remove(`ppt/notesSlides/_rels/notesSlide${i}.xml.rels`);
}

zip.remove("ppt/notesMasters/notesMaster1.xml");
zip.remove("ppt/notesMasters/_rels/notesMaster1.xml.rels");

const contentTypesPath = "[Content_Types].xml";
let contentTypes = await zip.file(contentTypesPath).async("string");
contentTypes = contentTypes.replace(/<Override\b[^>]*PartName="\/ppt\/notesSlides\/notesSlide\d+\.xml"[^>]*\/>/g, "");
contentTypes = contentTypes.replace(/<Override\b[^>]*PartName="\/ppt\/notesMasters\/notesMaster1\.xml"[^>]*\/>/g, "");
zip.file(contentTypesPath, contentTypes);

await fs.mkdir(path.dirname(outputPath), { recursive: true });
const result = await zip.generateAsync({ type: "nodebuffer", compression: "DEFLATE", compressionOptions: { level: 6 } });
await fs.writeFile(outputPath, result);
console.log(outputPath);
