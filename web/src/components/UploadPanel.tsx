import { useRef, useState } from "react";
import {
  ACCEPTED_EXTENSIONS,
  MAX_UPLOAD_MB,
  uploadMaterials,
  type FileReport,
} from "../protocol";

type Row = {
  key: string;
  name: string;
  status: "uploading" | FileReport["status"];
  chunkCount?: number;
  error?: string;
};

type Props = {
  onUploaded: (names: string[]) => void;
};

export default function UploadPanel({ onUploaded }: Props) {
  const [rows, setRows] = useState<Row[]>([]);
  const [busy, setBusy] = useState(false);
  const [requestError, setRequestError] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);

  const upload = async (files: FileList | File[]) => {
    const list = Array.from(files);
    if (list.length === 0) return;
    setBusy(true);
    setRequestError(null);
    setRows(
      list.map((file, i) => ({
        key: `${file.name}-${i}`,
        name: file.name,
        status: "uploading",
      })),
    );
    try {
      const report = await uploadMaterials(list);
      if ("detail" in report) {
        setRequestError(`The server rejected the upload: ${report.detail}`);
        setRows([]);
        return;
      }
      setRows(
        report.files.map((file, i) => ({
          key: `${file.name}-${i}`,
          name: file.name,
          status: file.status,
          chunkCount: file.chunk_count,
          error: file.error ?? undefined,
        })),
      );
      onUploaded(
        report.files
          .filter((file) => file.status === "ok")
          .map((file) => file.name),
      );
    } catch (error) {
      setRequestError(error instanceof Error ? error.message : String(error));
      setRows([]);
    } finally {
      setBusy(false);
    }
  };

  const onDrop = (event: React.DragEvent) => {
    event.preventDefault();
    setDragging(false);
    if (!busy) void upload(event.dataTransfer.files);
  };

  return (
    <section className="panel" aria-labelledby="upload-title">
      <h2 id="upload-title">Course materials</h2>
      <p className="muted">
        Accepted: {ACCEPTED_EXTENSIONS.join(", ")} — up to {MAX_UPLOAD_MB} MB
        per file. Files are only parsed for now; the tutor is connected in a
        later sprint.
      </p>
      <div
        className={`dropzone${dragging ? " dragging" : ""}`}
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        role="button"
        tabIndex={0}
        aria-label="Drop course materials here or press Enter to choose files"
        onClick={() => picker.current?.click()}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ")
            picker.current?.click();
        }}
      >
        <p>
          {dragging ? "Drop the files to upload" : "Drag and drop files here"}
        </p>
        <button
          type="button"
          onClick={(event) => {
            event.stopPropagation();
            picker.current?.click();
          }}
        >
          Choose files
        </button>
        <input
          ref={picker}
          type="file"
          multiple
          accept={ACCEPTED_EXTENSIONS.join(",")}
          hidden
          data-testid="file-input"
          onChange={(event) => {
            void upload(event.target.files ?? []);
            event.target.value = "";
          }}
        />
      </div>

      {requestError && (
        <p className="notice error" role="alert">
          {requestError}
        </p>
      )}
      {rows.length > 0 && (
        <ul className="files">
          {rows.map((row) => (
            <li
              key={row.key}
              className={`file ${row.status}`}
              data-testid="file-row"
            >
              <span className="name">{row.name}</span>
              {row.status === "uploading" && (
                <span className="muted">uploading…</span>
              )}
              {row.status === "ok" && (
                <span className="ok">
                  uploaded — {row.chunkCount}{" "}
                  {row.chunkCount === 1 ? "chunk" : "chunks"}
                </span>
              )}
              {row.status === "error" && (
                <span className="notice error" role="alert">
                  {row.error}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
