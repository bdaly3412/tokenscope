import sys, json, statistics as st, pathlib, collections

root = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).parent.parent / "runs"
for phase in ["before", "after"]:
    vals = collections.defaultdict(lambda: collections.defaultdict(list))
    for i in range(1, 8):
        for line in (root / f"{phase}{i}.log").read_text().splitlines():
            a = line.split()
            if a[0] == "frames":
                n = a[1]
                vals[n]["jump"].append(float(a[3].rstrip(",")))
                vals[n]["gap"].append(float(a[4]))
            if a[0] == "filter":
                vals[n]["filter"].append(float(a[1]))
            if a[0] in ["7", "65", "650", "6500"]:
                t = json.loads(a[2])
                if a[1] == "0":
                    for k in ("head", "draw", "done"):
                        vals[n][k].append(t[k])
                    for k, v in zip(("rss", "peak", "cpu"), a[3:]):
                        vals[n][k].append(float(v))
                else:
                    vals[n]["warm"].append(t["done"])
    for n, d in vals.items():
        print(phase, n, {k: round(st.median(v), 2) for k, v in d.items()})


for phase in ["before", "after"]:
    samples = collections.defaultdict(list)
    for file in sorted(root.glob(f"host-{phase}*.txt")):
        for line in file.read_text().splitlines():
            fields = line.split()
            if fields and fields[0] in ("65", "6500"):
                samples[(fields[0], "warm" if int(fields[1]) else "cold")].append(float(fields[3]))
    for key, values in samples.items():
        print(phase, key, round(st.median(values), 1))
