export type Folder = { id: number; parent: number; name: string };
export type References = Record<
  string,
  { queue?: number; pending?: number; printing?: number }
>;
export type Organization = {
  studio?: boolean;
  references?: References;
  referenceError?: boolean;
  deferred?: number;
  cleanup?: { deleted: number; skipped: number; protected: References };
  pins?: string[];
  revision: number;
  folders: Folder[];
  placements: Record<string, number>;
  names?: Record<string, string>;
  trash?: Record<string, number>;
  hidden?: Record<number, number>;
};

export type Pane = "studio" | "trash";
export type EditMode =
  | "create"
  | "edit"
  | "pin"
  | "unpin"
  | "rename"
  | "move"
  | "remove"
  | "trash"
  | "restore"
  | "purge"
  | "empty";
export type Entry = { key: string; name: string; folder?: Folder };

export function seen(kind: "recent" | "transfers"): Record<string, number> {
  try {
    const entries = Object.entries<number>(
      JSON.parse(localStorage.getItem("labtender.files." + kind) || "{}"),
    );
    return Object.fromEntries(
      entries.filter(
        ([k, v]) => /^[0-9a-f]{64}$/.test(k) && Number.isFinite(v),
      ),
    );
  } catch {
    return {};
  }
}
export function remember(kind: "recent" | "transfers", keys: string[]) {
  try {
    const record = seen(kind);
    for (const k of keys) record[k] = Date.now() / 1000;
    localStorage.setItem(
      "labtender.files." + kind,
      JSON.stringify(
        Object.fromEntries(
          Object.entries(record)
            .sort((a, b) => b[1] - a[1])
            .slice(0, 200),
        ),
      ),
    );
  } catch {}
}
export function folderPath(byId: Map<number, Folder>, id: number) {
  const path: Folder[] = [];
  let folder = byId.get(id);
  while (folder && path.length < byId.size) {
    path.unshift(folder);
    folder = byId.get(folder.parent);
  }
  return path;
}
