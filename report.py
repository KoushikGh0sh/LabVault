"""Build the project report and PNG exhibits from a validated results directory."""
from pathlib import Path
import csv
import json
import math
from io import BytesIO
import sys

import pypdfium2 as pdfium
from reportlab.lib.colors import HexColor
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen.canvas import Canvas
from reportlab.pdfbase.pdfmetrics import stringWidth

from summarize import DATA, summarize

ROOT = Path(__file__).resolve().parent
M = 1048576
INK, TEAL, GREY, PALE, LINE = "#112E40", "#006E63", "#415D6E", "#E6F5F0", "#D3E0E4"
BLUE, COPPER, VIOLET = "#3E6792", "#B34D25", "#81638E"
W, H = 612, 792
L, R = 46, 566
regular, bold = "Helvetica", "Helvetica-Bold"
folder = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
host = json.loads((folder / "host.json").read_text())
summary = summarize(folder)
rows = {(r["case"], r["config"], r["step"], r["operation"]): r for r in summary}
count = sum(r["verified"] for r in summary if r["operation"] == "restore")
chosen = (folder / "selected.txt").read_text().strip()
k, policy, workers = chosen.split("-")
pool = [f"{k}-{policy}-{n}" for n in [1, 2, 4]]
methods = ["full", "whole", "16-raw-1", "64-raw-1", "256-raw-1"]
names = ["Full copy", "Whole file", "16 KiB", "64 KiB", "256 KiB"]
colors = [COPPER, BLUE, VIOLET, TEAL, "#88701A"]
policies = [f"{k}-{p}-1" for p in ["raw", "always", "s0", "s5", "s10"]]
policy_names = ["Raw", "Always", "Selective 0%", "Selective 5%", "Selective 10%"]
policy_name = policy_names[policies.index(chosen[:-1] + "1")]
output = folder / "LabVault_Report.pdf"
doc = Canvas(str(output), pagesize=(W, H))
doc.setTitle("LabVault | Experimental results and recovery tests")
doc.setAuthor("LabVault project")
c = doc
page = 0


def m(config, v=10, key="allocated_after", case="overwrite", op="save", agg="median"):
    return rows[case, config, v, op][key + "_" + agg]


def ms(config, v=10, case="overwrite", op="save", agg="median"):
    return m(config, v, "elapsed_ms", case, op, agg)


def mib(config, v=10, case="overwrite"):
    return m(config, v, "allocated_after", case) / M


def time_range(config, v, case="overwrite", op="save", scale=1, digits=0):
    lo, hi = [ms(config, v, case, op, z)/scale for z in ("min", "max")]
    return f"{lo:.{digits}f}–{hi:.{digits}f}"


def text(x, y, s, size=10, color=INK, font=regular, align="left", limit=None):
    s = str(s)
    if limit and stringWidth(s, font, size) > limit:
        raise ValueError(f"Text exceeds {limit} pt: {s}")
    c.setFont(font, size)
    c.setFillColor(HexColor(color))
    {"left": c.drawString, "right": c.drawRightString, "center": c.drawCentredString}[align](x, y, s)


def line(x1, y1, x2, y2, color=LINE, width=.6):
    c.setStrokeColor(HexColor(color))
    c.setLineWidth(width)
    c.line(x1, y1, x2, y2)


def para(y, sentence, size=11, color=GREY, x=L, width=R-L, gap=15.5):
    for row in simpleSplit(sentence, regular, size, width):
        text(x, y, row, size, color)
        y -= gap
    return y


def heading(y, title):
    text(L, y, title, 14, INK, bold, limit=R-L)


def start(section, title):
    global page
    page += 1
    text(L, 750, "LABVAULT     /     CSE 323", 9, TEAL, bold)
    text(R, 750, section.upper(), 9, GREY, bold, "right")
    line(L, 738, R, 738)
    text(L, 692, title, 25, INK, bold, limit=R-L)


def finish(source):
    line(L, 48, R, 48)
    text(L, 30, source, 8, GREY, limit=471)
    text(R, 30, f"{page:02}   /   06", 9, TEAL, bold, "right")
    c.showPage()


def table(top, headings, values, widths, emphasis=None, height=25):
    assert sum(widths) == R-L
    for i, row in enumerate([headings] + values):
        y = top - height*(i+1)
        hot = i > 0 and row[0] == emphasis
        if not i or hot:
            c.setFillColor(HexColor(INK if not i else PALE))
            c.rect(L, y, R-L, height, stroke=0, fill=1)
        x = L
        for j, (value, width) in enumerate(zip(row, widths)):
            text(x + 7 if j == 0 else x + width - 7, y + height*.5 - 3.35, value,
                 9 if not i else 10, "#FFFFFF" if not i else TEAL if hot else INK,
                 bold if hot or not i else regular, "right" if j else "left", width-12)
            x += width
        line(L, y, R, y)
    return y


def plot(name, bottom, draw):
    global c
    mem = BytesIO()
    c = Canvas(mem, pagesize=(520, 230))
    draw()
    c.showPage()
    c.save()
    pdf = pdfium.PdfDocument(mem.getvalue())
    pdf[0].render(scale=3).to_pil().save(folder / (name + ".png"))
    pdf.close()
    c = doc
    c.saveState()
    c.translate(L, bottom)
    draw()
    c.restoreState()


def grid(label, ymax, nticks=4, ymin=0, right=505):
    text(0, 217, label, 10, GREY, bold)
    for i in range(nticks+1):
        y = 33 + i*159/nticks
        value = ymin + (ymax-ymin)*i/nticks
        text(36, y-3, f"{value:g}", 9, GREY, align="right")
        line(44, y, right, y)
    return lambda v: 33 + 159*(v-ymin)/(ymax-ymin)


def series():
    y = grid("Total allocated storage (MiB)", 350, 5, right=411)
    x = lambda v: 48 + (v-1)*40
    for v in range(1, 11):
        text(x(v), 15, f"V{v}", 9, GREY, align="center")
    # Separate labels at the right margin keep the three nearby block lines readable.
    for idx, config in enumerate(methods):
        color = colors[idx]
        points = [(x(v), y(mib(config, v))) for v in range(1, 11)]
        for (a,b), (d,e) in zip(points, points[1:]):
            line(a,b,d,e,color,1.8 if idx != 4 else 1.1)
        for a,b in points:
            c.setFillColor(HexColor(color))
            c.circle(a,b,2,stroke=0,fill=1)
        label_y = [181, 100, 81, 43, 62][idx]
        line(410,points[-1][1],427,label_y+3,color,.8)
        text(431, label_y, f"{names[idx]}  {mib(config):.2f}", 9, color, bold)
    text(222, 217, "Median after each save", 9, GREY)


def scatter():
    pairs = [(ms(key, 10, op="restore"), mib(key)) for key in methods[2:]]
    y = grid("Allocated space after V10 (MiB)", 43, 5, 33)
    lo = math.floor((min(a for a,b in pairs) - 20)/10)*10
    step = max(10, math.ceil((max(a for a,b in pairs)+20-lo)/40)*10)
    x = lambda v: 44 + (v-lo) * 461 / (4*step)
    for i in range(5):
        text(x(lo+i*step), 19, lo+i*step, 9, GREY, align="center")
    text(274, 3, "Median time to restore V10 (ms)", 10, GREY, align="center")
    for i, (a,b) in enumerate(pairs, 2):
        c.setFillColor(HexColor(colors[i]))
        c.circle(x(a),y(b),4,stroke=0,fill=1)
        align = "right" if x(a) > 386 else "left"
        dx = -8 if align == "right" else 8
        text(x(a)+dx,y(b)+(9 if i != 4 else -15),f"{names[i]}   {a:.0f} ms",9.8,colors[i],bold,align)


def worker_chart():
    peak = max(ms(cfg,1,case) for cfg in pool for case in ("large","small"))/1000
    top = math.ceil(peak/4)*4
    y = grid("Median first save (seconds)", top)
    for pos, color, label in [(254,TEAL,"16 large files"),(374,BLUE,"2,000 small files")]:
        line(pos,220,pos+16,220,color,5)
        text(pos+22,217,label,9.6,INK)
    for j, cfg in enumerate(pool):
        center = 120 + 151*j
        text(center,13,["1 worker","2 workers","4 workers"][j],10,GREY,align="center")
        for delta, case, color in [(-23,"large",TEAL),(23,"small",BLUE)]:
            val = ms(cfg,1,case)/1000
            c.setFillColor(HexColor(color))
            c.rect(center+delta-19,33,38,y(val)-33,fill=1,stroke=0)
            text(center+delta,y(val)+5,f"{val:.2f}",9.7,color,bold,"center")


def build():
    best = f"{k}-raw-1"
    saved = 100*(1 - mib(best)/mib("whole"))
    fastest = min(methods, key=lambda a:ms(a))
    tries = host["trials"]
    start("Project results", "LabVault")
    text(L,660,"Versioned backup and recovery for programming labs",16,TEAL,bold)
    para(621, f"After ten versions, {k} KiB blocks used {mib(best):.2f} MiB on disk. Reusing whole files used "
         f"{mib('whole'):.2f} MiB. The measured reduction of {saved:.1f}% "
         f"{'met' if saved >= 40 else 'missed'} the 40% target for this overwrite workload.",13,INK,gap=18)
    plot("storage", 323, series)
    heading(294,"What the experiment measured")
    para(271,f"Each trial started with eight distinct 4 MiB files. Nine saves replaced 4 KiB at the 1 MiB offset "
         f"in the first file. Each replacement used different bytes. Each series shows the median of {tries} fresh "
         "stores per method with raw payloads and a single worker.")
    heading(193,"The smallest store and the fastest save")
    fastest_name = "Whole-file reuse" if fastest == "whole" else names[methods.index(fastest)]
    para(170,f"{fastest_name} had the shortest median V10 save at {ms(fastest):.0f} ms. "
         f"The {k} KiB run took {ms(best):.0f} ms. Reusing data saves writes, but LabVault still reads and "
         "hashes each file and checks the objects it will reuse.")
    text(L,82,f"{count} independent restore checks passed. No benchmark trial failed.",11.5,TEAL,bold)
    finish("Source   LabVault overwrite trials, V1–V10. Disk totals exclude the activity log.")

    start("Recovery", "Recovering one file after a failed save")
    para(661,"A student can recover an earlier main.c without replacing later edits in the rest of the project. "
         "LabVault writes the selected file or the complete tree to a new directory. It verifies each block "
         "and the final file size and SHA-256 hash before exposing that directory.")
    doc.drawImage(str(ROOT/"results/recovery.png"), L, 247, 520, 359, preserveAspectRatio=True)
    para(229,"The desktop test killed V3 immediately before publication. History showed V1 and V2. The restored "
         "main.c matched V2 byte for byte, and the later edit remained in the working folder.",9.5,gap=13)
    heading(175,"How LabVault commits a version")
    para(152,"Workers publish immutable objects by hash. The coordinator waits for all workers, checks the "
         "references and syncs the object directory. A single rename publishes the version manifest last. "
         "A second test killed the writer immediately after the rename and verified the complete V3.")
    para(84,"The tests cover process interruption on one PC. Disk failure and sudden power loss remain untested.",10,TEAL)
    finish("Evidence   tests/gui_demo.py, results/recovery.png and tests/test_labvault.py")

    start("Block size", "The cost of smaller blocks")
    para(661,"A smaller block reduces the payload of a local overwrite. It also creates more objects, each "
         "with a header and a separate filesystem allocation. The initial save must sync each new object.")
    plot("space-restore", 391, scatter)
    table(367, ["Method","V1 save (s)","V10 save (ms)","V10 restore (ms)","V10 size (MiB)"],
          [[name, f"{ms(cfg,1)/1000:.2f}",f"{ms(cfg):.0f}",f"{ms(cfg,op='restore'):.0f}",f"{mib(cfg):.2f}"]
           for name,cfg in zip(names,methods)], [108,84,104,119,105], f"{k} KiB", 23)
    heading(199,"Why a one-byte insertion costs more")
    aligned = int(m("64-raw-1",2,"new_payload_bytes")/1024)
    crossing = int(m("64-raw-1",4,"new_payload_bytes","edges")/1024)
    insert = int(m("64-raw-1",5,"new_payload_bytes","edges"))
    para(176,f"At 64 KiB, an aligned 4 KiB overwrite added {aligned} KiB of data. An overwrite across a block boundary "
         f"added {crossing} KiB. Inserting one byte at the front moved every later boundary in the file and added "
         f"{insert:,} bytes. The other seven files still shared their original data.")
    para(100,"Saving the folder unchanged and then renaming one file added zero new payload bytes in both reuse modes.",10,TEAL)
    finish("Source   overwrite.csv and edges.csv. All times and sizes in the table are medians.")

    start("Compression","Choosing when to compress")
    para(661,f"One worker saved source code, repeated text, a ZIP file and random bytes in {k} KiB blocks. "
         "The second save overwrote 4 KiB of the source file. Fresh stores prevented previously encoded "
         "objects from carrying over between policies.")
    table(590,["Policy","V2 size (MiB)","V1 save (ms)","V1 range (ms)","V1 skips"],
          [[label,f"{mib(cfg,2,'mixed'):.2f}",f"{ms(cfg,1,'mixed'):.0f}",time_range(cfg,1,"mixed"),
            f"{m(cfg,1,'skipped','mixed'):.0f}"] for label,cfg in zip(policy_names,policies)],
          [127,100,101,112,80],policy_name,27)
    heading(391,"How the threshold works")
    para(368,"For blocks of at least 16 KiB, the worker compresses the first 4 KiB with zlib level 1. "
         "If the sample saves too little, the worker stores the raw block. Otherwise it tests the entire block. "
         "The final comparison includes a 24-byte header on both sides. Small blocks skip sampling.")
    heading(283,"Which setting to use")
    cfg = chosen[:-1] + "1"
    para(260,f"{policy_name} used {mib(cfg,2,'mixed'):.2f} MiB for two versions compared with "
         f"{mib(policies[0],2,'mixed'):.2f} MiB raw. Among policies within 1% of the smallest store, "
         "the runner chose the shortest median first save. This is a tie-breaking rule for this PC. "
         "The observed timing ranges overlap.")
    para(162,f"At the selected setting the first save sampled {m(cfg,1,'sampled','mixed'):.0f} blocks and skipped "
         f"{m(cfg,1,'skipped','mixed'):.0f} full compression attempts. Sampling consumed "
         f"{m(cfg,1,'sample_cpu_ns','mixed')/1e6:.2f} ms of thread CPU time at the median. "
         "An incompressible prefix can hide compressible data later in the same block.")
    finish("Source   mixed.csv. V1 range shows minimum to maximum. Skips count decisions after sampling.")

    start("Concurrency","How many workers to use")
    para(661,f"The scanner fed an eight-slot queue. Each run used {k} KiB blocks and {policy_name.lower()} "
         "compression. The workloads test different file sizes and total bytes. Compare workers within each workload.")
    plot("workers",385,worker_chart)
    table(368,["Workers","Large (s)","Large range (s)","Small (s)","Small range (s)","Peak (MiB)"],
          [[cfg.split("-")[-1],f"{ms(cfg,1,'large')/1000:.2f}",time_range(cfg,1,"large",scale=1000,digits=2),
            f"{ms(cfg,1,'small')/1000:.2f}",time_range(cfg,1,"small",scale=1000,digits=2),
            f"{max(m(cfg,1,'peak_kib',c) for c in ('small','large'))/1024:.2f}"] for cfg in pool],
          [64,73,111,68,110,94],workers,25)
    para(249,"Ranges span the fastest to slowest trial. Peak is the larger of the two median peak resident memory readings.",9.5,gap=13)
    heading(198,f"Why the runner selected {workers} workers on this PC")
    para(175,f"With {workers} workers, the first save ran {ms(pool[0],1,'large')/ms(chosen,1,'large'):.2f} times "
         "as fast as one worker on sixteen 8 MiB files. The speedup for 2,000 small files was "
         f"{ms(pool[0],1,'small')/ms(chosen,1,'small'):.2f} times. The runner favors lower peak memory among "
         "settings within 5% of the fastest median on both workloads. If none qualify, it minimizes the larger "
         "relative slowdown.")
    finish("Source   large.csv and small.csv, initial save. Each run used a fresh process and store.")

    start("Methods and scope","Reproducing the results")
    text(L,656,f"{k} KiB blocks, {workers} workers, 8 slots, {policy_name.lower()} compression",15,TEAL,bold)
    para(627,f"The default block size minimizes allocation at V10. The mixed-file comparison sets the compression "
         "policy. Worker trials then fix both settings and vary concurrency. These decisions apply to this "
         "machine and the tested workloads. Other storage devices may favor different choices.")
    heading(548,"Environment and trial order")
    para(524,f"{host['cpu']}, {host['threads']} logical processors under WSL 2. GCC {host['compiler'].split()[-1]} "
         f"built the C engine with optimization enabled. Python {host['python']} generated deterministic data in "
         f"{host['temp']} on {host['fs']}. Each configuration ran {tries} times. The runner reversed the order "
         "on alternating trials and restored every version after the last save.")
    heading(425,"Independent checks and accounting")
    para(401,"Before each save, the runner recorded a SHA-256 digest of sorted paths and file hashes. It repeated "
         "the calculation on each restore. Timing uses a monotonic clock inside the CLI and excludes fixture "
         "generation, independent checks and activity logging. The runner sampled allocated bytes as st_blocks "
         "times 512 for the entire repository, including directories and unreferenced objects. It counted runs/ "
         "separately. The raw CSVs include logical sizes, process CPU time and application I/O.")
    heading(284,"Commands from the project directory")
    for i, (key, explanation) in enumerate([
        ("make test", "Exercise the recovery, corruption and synchronization checks."),
        ("make demo", "Capture an interrupted save and verified recovery in the Tk client."),
        ("make benchmark", "Rebuild raw trials, independent digests and the summary CSV."),
        ("make report", "Generate this report and the figures from the submitted CSVs.")]):
        text(L,257-i*22,key,10,TEAL,"Courier-Bold")
        text(171,257-i*22,explanation,10,GREY,limit=R-171)
    para(146,"Keep the source quiet during a save. LabVault retries a changing file once, but separate file reads "
         "can span different edits. Shared object damage can affect several versions. Keep an independent "
         "copy of important files on another device.",10.5)
    finish("Reproduction details   README.md, bench.py, summarize.py and results/week4/host.json")
    doc.save()
    print(output)


if __name__ == "__main__":
    build()
