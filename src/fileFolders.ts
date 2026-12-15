export type Folder = { id: number; parent: number; name: string };
export type Organization = {
  revision: number;
  folders: Folder[];
  placements: Record<string, number>;
};

// Only the navigation view has an "all" value. Parent 0 is the root for
// folders and means "unfiled" for documents.
export const ALL_FILES = -1;
export function folderPath(byId: Map<number, Folder>, id: number) {
  const path: Folder[] = [];
  let folder = byId.get(id);
  while (folder && path.length < byId.size) {
    path.unshift(folder);
    folder = byId.get(folder.parent);
  }
  return path;
}
