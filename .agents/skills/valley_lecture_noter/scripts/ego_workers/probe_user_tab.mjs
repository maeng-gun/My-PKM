// Probe open user tabs in ego-browser for Valley AI special-lectures URLs.
// Always hands control back immediately without closing any user tab.

const fs = await import("node:fs/promises");

const jobFile = globalThis.__VLN_JOB_FILE;
if (!jobFile) {
  console.error(JSON.stringify({ ok: false, error: "Missing globalThis.__VLN_JOB_FILE" }));
  process.exit(1);
}

const job = JSON.parse(await fs.readFile(jobFile, "utf8"));
const pattern = job.lectureUrlPattern || "valley.town/neuron-club/special-lectures";
const trainingPattern = job.trainingUrlPattern || "valley.town/training/";
const specialDetailRegex = /valley\.town\/neuron-club\/special-lectures\/([^/?#]+)/i;
const trainingDetailRegex = /valley\.town\/training\/([^/?#]+)\/lecture\/([^/?#]+)/i;

const matches = [];
const allTabs = [];

const spaces = await listTaskSpaces();
const userSpaces = spaces.filter((s) => s.ownership === "user");

for (const sp of userSpaces) {
  let task = null;
  try {
    task = await claimTaskSpace(sp.id);
    const tabs = await task.tabs();
    for (const tab of tabs) {
      const url = tab.url || "";
      const lowerUrl = url.toLowerCase();
      allTabs.push({ spaceId: sp.id, spaceName: sp.name || "", title: tab.title || "", url, active: !!tab.active });
      if (
        lowerUrl.includes(pattern.toLowerCase()) ||
        lowerUrl.includes(trainingPattern.toLowerCase()) ||
        lowerUrl.includes("valley.town")
      ) {
        const specialMatch = url.match(specialDetailRegex);
        const trainingMatch = url.match(trainingDetailRegex);
        const isSpecialLectures = lowerUrl.includes("special-lectures");
        const isTraining = lowerUrl.includes("/training");
        const isDetailPage = Boolean(specialMatch || trainingMatch);
        const lectureType = trainingMatch ? "training" : (specialMatch ? "special_lecture" : null);
        const programSlug = trainingMatch ? trainingMatch[1] : null;
        const lectureId = trainingMatch ? trainingMatch[2] : (specialMatch ? specialMatch[1] : null);
        matches.push({
          spaceId: sp.id,
          spaceName: sp.name || "",
          title: tab.title || "",
          url,
          active: !!tab.active,
          isSpecialLectures,
          isTraining,
          isDetailPage,
          lectureType,
          programSlug,
          lectureId,
        });
      }
    }
  } catch (err) {
    // Skip spaces that cannot be claimed right now
  } finally {
    if (task) {
      try {
        await task.finish({ keep: [] });
      } catch (e) {
        // Ignore finish errors on user space
      }
    }
  }
}

// Prioritize: detail page > active > (special-lectures or training) > any valley.town tab
matches.sort((a, b) => {
  if (a.isDetailPage !== b.isDetailPage) return a.isDetailPage ? -1 : 1;
  if (a.active !== b.active) return a.active ? -1 : 1;
  const aTarget = a.isSpecialLectures || a.isTraining;
  const bTarget = b.isSpecialLectures || b.isTraining;
  if (aTarget !== bTarget) return aTarget ? -1 : 1;
  return 0;
});

const result = {
  ok: true,
  selected: matches.length > 0 ? matches[0] : null,
  matches,
  userSpaceCount: userSpaces.length,
};

await fs.writeFile(job.outFile, JSON.stringify(result, null, 2), "utf8");
console.log(JSON.stringify({ ok: true, selectedUrl: result.selected ? result.selected.url : null, matchCount: matches.length }));
