// Re-claim Space 0 briefly, pause and close ONLY our temporary lecture tab,
// leaving all user-owned tabs untouched.

const fs = await import("node:fs/promises");

const jobFile = globalThis.__VLN_JOB_FILE;
if (!jobFile) {
  console.error(JSON.stringify({ ok: false, error: "Missing globalThis.__VLN_JOB_FILE" }));
  process.exit(1);
}

const job = JSON.parse(await fs.readFile(jobFile, "utf8"));
const spaceId = job.spaceId !== undefined && job.spaceId !== null ? Number(job.spaceId) : 0;
const tempTabLabel = job.tempTabLabel || null;
const restoreUrl = job.restoreUrl || null;

const spaces = await listTaskSpaces();
const sp = spaces.find((s) => s.id === spaceId);
if (!sp) {
  const res = { ok: true, note: "Space not found", spaceId };
  await fs.writeFile(job.outFile, JSON.stringify(res, null, 2), "utf8");
  console.log(JSON.stringify(res));
  process.exit(0);
}

const task = sp.ownership === "user"
  ? await claimTaskSpace(spaceId)
  : sp.ownership === "agentDelegatedToUser"
    ? await takeOverTaskSpace(spaceId)
    : await useTaskSpace(spaceId);

let endInfo = null;
try {
  if (tempTabLabel) {
    const tabs = await task.tabs();
    const match = tabs.find((t) => t.label === tempTabLabel);
    if (match) {
      const p = task.page(tempTabLabel);
      endInfo = await p.evaluate(() => {
        const v = document.querySelector("video");
        const info = {
          currentTime: v ? v.currentTime : 0,
          duration: v && Number.isFinite(v.duration) ? v.duration : 0,
          playbackRate: v ? v.playbackRate : 1.0,
          audioDecodedBytes: v && typeof v.webkitAudioDecodedByteCount === "number" ? v.webkitAudioDecodedByteCount : -1,
        };
        if (v) v.pause();
        return info;
      }).catch(() => null);
      if (restoreUrl && match.openedBy === "unknown") {
        await p.goto(restoreUrl).catch(() => {});
      }
    }
  }
} finally {
  // keep: [] closes ONLY agent-created pages; user tabs ALWAYS stay open.
  await task.finish({ keep: [] }).catch(() => {});
}

const res = {
  ok: true,
  spaceId,
  closedTab: tempTabLabel,
  end_video_time_sec: endInfo ? Number(endInfo.currentTime.toFixed(3)) : null,
  duration_sec: endInfo ? Math.round(endInfo.duration) : null,
  actual_playback_rate: endInfo ? endInfo.playbackRate : null,
  audio_decoded_bytes: endInfo ? endInfo.audioDecodedBytes : -1,
};
await fs.writeFile(job.outFile, JSON.stringify(res, null, 2), "utf8");
console.log(JSON.stringify(res));
