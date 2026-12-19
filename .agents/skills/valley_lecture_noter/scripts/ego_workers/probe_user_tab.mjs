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
const detailRegex = new RegExp("valley\\.town/neuron-club/special-lectures/([^/?#]+)", "i");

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
      allTabs.push({ spaceId: sp.id, spaceName: sp.name || "", title: tab.title || "", url, active: !!tab.active });
      if (url.toLowerCase().includes(pattern.toLowerCase()) || url.toLowerCase().includes("valley.town")) {
        const detailMatch = url.match(detailRegex);
        matches.push({
          spaceId: sp.id,
          spaceName: sp.name || "",
          title: tab.title || "",
          url,
          active: !!tab.active,
          isSpecialLectures: url.toLowerCase().includes("special-lectures"),
          isDetailPage: Boolean(detailMatch),
          lectureId: detailMatch ? detailMatch[1] : null,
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

// Prioritize: detail page (active first) > special-lectures list page > any valley.town tab
matches.sort((a, b) => {
  if (a.isDetailPage !== b.isDetailPage) return a.isDetailPage ? -1 : 1;
  if (a.isSpecialLectures !== b.isSpecialLectures) return a.isSpecialLectures ? -1 : 1;
  if (a.active !== b.active) return a.active ? -1 : 1;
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
