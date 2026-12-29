import { Directory, Filesystem } from "@capacitor/filesystem";
import { checkHash } from "../photos";
import type { PhotoFiles } from "./sqlite";

function location(hash: string) {
  checkHash(hash);
  return { path: "StudyImages/" + hash + ".jpg", directory: Directory.Library };
}

export const nativePhotos: PhotoFiles = {
  async read(hash) {
    const { data } = await Filesystem.readFile(location(hash));
    if (typeof data !== "string") throw new Error("无法读取本机图片");
    return data;
  },
  async write({ hash, data }) {
    await Filesystem.writeFile({ ...location(hash), data, recursive: true });
  },
};
