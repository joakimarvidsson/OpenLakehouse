// Hand files to the assistant (ADR-0102): they are uploaded to the landing zone, and the message asks to load them. What
// the assistant then proposes still has to be started by the person.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef, type ChangeEvent } from "react";
import { api } from "../api/endpoints";
import { DATA_EXT, DOCUMENT_EXT, loadMessage, uploadFolder } from "../lib/ingest";
import { ErrorState } from "./ui";

export default function AddFiles({ onAdded, disabled }: { onAdded: (message: string) => void; disabled?: boolean }) {
  const qc = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const upload = useMutation({
    mutationFn: async (files: File[]) => {
      const folder = uploadFolder(new Date()); // a new one each time, so that no earlier file is replaced
      const paths: string[] = [];
      for (const f of files) paths.push((await api.uploadLanding(f, folder)).path);
      return paths;
    },
    onSuccess: (paths) => onAdded(loadMessage(paths)),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["landing-files"] });
      if (input.current) input.current.value = "";
    },
  });
  const onFiles = (e: ChangeEvent<HTMLInputElement>) => {
    const files = [...(e.target.files ?? [])];
    if (files.length) upload.mutate(files);
  };
  return (
    <>
      <input
        ref={input}
        type="file"
        multiple
        hidden
        aria-label="Files to load"
        accept={[...DATA_EXT, ...DOCUMENT_EXT].join(",")}
        onChange={onFiles}
        data-testid="agent-files"
      />
      <button
        className="btn"
        type="button"
        onClick={() => input.current?.click()}
        disabled={disabled || upload.isPending}
        title="Upload files, then ask the assistant to load them into a table"
      >
        {upload.isPending ? "Uploading" : "Add files"}
      </button>
      {upload.isError && <ErrorState error={upload.error} title="Could not upload" />}
    </>
  );
}
