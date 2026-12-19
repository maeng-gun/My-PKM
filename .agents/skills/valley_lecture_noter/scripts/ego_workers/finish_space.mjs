// Cleanly close the isolated valley-lecture-noter TaskSpace.

const fs = await import("node:fs/promises");

const jobFile = globalThis.__VLN_JOB_FILE;
let spaceName = "valley-lecture-noter";
if (jobFile) {
  try {
    const job = JSON.parse(await fs.readFile(jobFile, "utf8"));
    spaceName = job.taskSpaceName || spaceName;
  } catch (e) {}
}

const spaces = await listTaskSpaces();
const target = spaces.find((s) => s.name === spaceName);
if (target) {
  let task = null;
  try {
    if (target.ownership === "user") {
      task = await claimTaskSpace(spaceName);
    } else if (target.ownership === "agentDelegatedToUser") {
      task = await takeOverTaskSpace(spaceName);
    } else {
      task = await useTaskSpace(spaceName);
    }
    await task.finish({ keep: [] });
    console.log(JSON.stringify({ ok: true, closed: spaceName }));
  } catch (e) {
    console.log(JSON.stringify({ ok: false, space: spaceName, error: String(e) }));
  }
} else {
  console.log(JSON.stringify({ ok: true, closed: null, note: "Space not found" }));
}
