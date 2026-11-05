#!/usr/bin/env python3
"""Plot a source-faithful S3 subgraph for papers (PNG/PDF + provenance JSON).

Requires matplotlib. Uses saved graphs only; never executes S2, S3, or S4.
"""
import argparse
from collections import defaultdict, deque
import hashlib
import json
from pathlib import Path
import textwrap

from render_transitions_html import build_payload


def select_graph(graph, nodes=None, path_to=None, center=None, radius=1):
    outgoing, adjacent = defaultdict(list), defaultdict(set)
    for i, edge in enumerate(graph["edges"]):
        outgoing[edge["from"]].append((i, edge["to"]))
        adjacent[edge["from"]].add(edge["to"])
        adjacent[edge["to"]].add(edge["from"])
    count = len(graph["states"])
    requested = nodes if nodes is not None else [path_to if path_to is not None else center if center is not None else graph["initial"]]
    if not requested or any(not 0 <= n < count for n in requested):
        raise ValueError("configuration index out of range")
    if path_to is not None:
        previous, queue = {graph["initial"]: None}, deque([graph["initial"]])
        while queue and path_to not in previous:
            for i, target in outgoing[queue.popleft()]:
                if target not in previous:
                    previous[target] = i
                    queue.append(target)
        if path_to not in previous:
            raise ValueError("no directed path to the requested configuration in this saved graph")
        chosen, edge_ids, current = {path_to}, [], path_to
        while current != graph["initial"]:
            i = previous[current]
            edge_ids.append(i)
            current = graph["edges"][i]["from"]
            chosen.add(current)
        return sorted(chosen), list(reversed(edge_ids))
    chosen = set(requested)
    if nodes is None:
        frontier = set(chosen)
        for _ in range(radius):
            frontier = {m for n in frontier for m in adjacent[n]} - chosen
            chosen.update(frontier)
    return sorted(chosen), [i for i, e in enumerate(graph["edges"]) if e["from"] in chosen and e["to"] in chosen]


def atom(value):
    if isinstance(value, bool):
        return str(value).lower()
    if not isinstance(value, dict):
        return str(value)
    if "fact" in value:
        f = value["fact"]
        return f"{f[0]}({', '.join(map(str, f[1:]))})"
    if "not" in value:
        return "not " + atom(value["not"])
    for key, separator in (("all", " and "), ("any", " or "), ("eq", " = ")):
        if key in value:
            return "(" + separator.join(atom(v) for v in value[key]) + ")"
    return json.dumps(value, ensure_ascii=False)


def layout(graph, nodes, edge_ids):
    # Shortest ranks within each selected component; cycles remain actual edges.
    outgoing, indegree = defaultdict(list), defaultdict(int)
    for i in edge_ids:
        e = graph["edges"][i]
        outgoing[e["from"]].append(e["to"])
        if e["from"] != e["to"]:
            indegree[e["to"]] += 1
    ranks = {}
    roots = [n for n in nodes if not indegree[n]]
    for root in roots + nodes:
        if root in ranks:
            continue
        ranks[root] = 0
        queue = deque([root])
        while queue:
            n = queue.popleft()
            for target in outgoing[n]:
                if target not in ranks:
                    ranks[target] = ranks[n] + 1
                    queue.append(target)
    layers = defaultdict(list)
    for n in nodes:
        layers[ranks[n]].append(n)
    return layers


def render(payload, nodes, edge_ids, args, outputs):
    try:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import pyplot as plt
        from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
    except ImportError as error:
        raise ValueError("matplotlib required; use a Python environment with matplotlib (here: /usr/bin/python3)") from error
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "pdf.fonttype": 42,
                         "svg.fonttype": "none", "savefig.facecolor": "white"})
    graph, metadata = payload["graph"], payload["metadata"] or {}
    ops = {o["id"]: o for o in metadata.get("operations", [])}
    constraints = {c["id"]: c for c in metadata.get("constraints", [])}
    labels, shown_facts = {}, {}
    for n in nodes:
        state = graph["states"][n]
        facts = [f for f in state["facts"] if (not args.facts or f[0] in args.facts)
                 and (not args.entities or any(entity in str(a) for entity in args.entities for a in f[1:]))]
        shown_facts[n] = facts[:args.max_facts]
        lines = [atom({"fact": f}) for f in shown_facts[n]] or ["(no displayed facts)"]
        if len(facts) > args.max_facts:
            lines.append(f"+ {len(facts)-args.max_facts} matching facts")
        pending = sum(d["status"] == "pending" for d in state["obligations"])
        lines += [f"pending(all): {pending}  |  V: {len(state['violations'])}"]
        labels[n] = "\n".join(textwrap.fill(line, 30) for line in lines)
    max_lines = max(label.count("\n")+1 for label in labels.values())
    bw, bh = 2.3, max(1.05, 0.27 + (max_lines+1)*0.155)
    layers = layout(graph, nodes, edge_ids)
    columns, rows = max(layers)+1, max(map(len, layers.values()))
    dx, dy = bw+1.15, bh+0.95
    width, height = columns*dx-1.15+0.5, rows*dy-0.95+1.2
    pos = {n: (0.25+bw/2+rank*dx, 0.4+bh/2+(rows-1)*dy/2+(len(ids)-1)*dy/2-j*dy)
           for rank, ids in layers.items() for j, n in enumerate(ids)}
    if args.direction == "TB":
        pos = {n: (0.25+bw/2+(rows-1)*dx/2+(len(ids)-1)*dx/2-j*dx,
                   0.4+bh/2+(columns-1-rank)*dy)
               for rank, ids in layers.items() for j, n in enumerate(ids)}
        width, height = rows*dx-1.15+0.5, columns*dy-0.95+1.2
    used = sorted({k for i in edge_ids for k in graph["edges"][i].get("semantic_constraints", [])})
    keys = {k: f"K{i+1}" for i, k in enumerate(used)}
    footnotes = []
    for key in used:
        c = constraints.get(key)
        if c:
            uid = c.get("source", {}).get("unit_id", "")
            footnotes.append(f"{keys[key]} ({c.get('phase', 'state')}): {atom(c.get('predicate'))}  [{uid}]")
        else:
            footnotes.append(f"{keys[key]}: {key} (constraint metadata unavailable)")
    wrap_width = max(45, int(width*15))
    footnotes = [textwrap.fill(line, wrap_width) for line in footnotes]
    note = f"Selected subgraph: {len(nodes)}/{len(graph['states'])} configurations, {len(edge_ids)}/{len(graph['edges'])} transitions. Facts are abbreviated; configurations are not merged."
    footnotes += [textwrap.fill(note, wrap_width)]
    footnotes += [textwrap.fill("Pending and violation counts refer to full configurations, including objects whose facts are not displayed.", wrap_width)]
    footnotes += [textwrap.fill("Solid: operation. Dashed: environment event. Red: recorded violation. K labels: constraints checked on this edge under their original scopes.", wrap_width)]
    if not graph["complete"]:
        footnotes.append("Exploration incomplete: missing successors may exist.")
    footer = 0.18*sum(line.count("\n")+1 for line in footnotes)+0.2
    fig = plt.figure(figsize=(width, height+footer))
    ax = fig.add_axes([0, footer/(height+footer), 1, height/(height+footer)])
    ax.set(xlim=(0,width), ylim=(0,height));ax.set_aspect("equal");ax.axis("off")
    ax.text(0.25,height-0.15,args.title or "S3 configuration transitions",fontsize=12,weight="bold",va="top")
    patches = {}
    for n, (x,y) in pos.items():
        state = graph["states"][n]
        color = "#ad3443" if state["violations"] else "#234c68"
        box = FancyBboxPatch((x-bw/2,y-bh/2),bw,bh,boxstyle="round,pad=0.01,rounding_size=0.05",
                             facecolor="#fff6f6" if state["violations"] else "#f5f8fa",edgecolor=color,linewidth=1.2,zorder=3)
        ax.add_patch(box);patches[n]=box
        ax.text(x,y+bh/2-0.1,rf"$C_{{{n}}}$"+("  (initial)" if n==graph["initial"] else ""),ha="center",va="top",fontsize=10.5,weight="bold",color=color,zorder=4)
        ax.text(x,y+bh/2-0.35,labels[n],ha="center",va="top",fontsize=8.5,linespacing=1.25,zorder=4)
    groups = defaultdict(list)
    for i in edge_ids:
        e = graph["edges"][i];groups[e["from"],e["to"]].append(i)
    for i in edge_ids:
        e=graph["edges"][i];a,b=e["from"],e["to"];x,y=pos[a];tx,ty=pos[b]
        group=groups[a,b];offset=group.index(i)-(len(group)-1)/2
        bad=bool(e.get("semantic_violations"));color="#ad3443" if bad else "#3a4c5a"
        rad=0.16*offset+(0.16 if (b,a) in groups and a!=b else 0)
        if a==b:
            start,end=(x-bw/3,y+bh/2),(x+bw/3,y+bh/2)
            arrow=FancyArrowPatch(start,end,connectionstyle="arc3,rad=-1.5",arrowstyle="-|>",mutation_scale=11,linewidth=1.1,color=color,zorder=2)
        else:
            arrow=FancyArrowPatch((x,y),(tx,ty),patchA=patches[a],patchB=patches[b],shrinkA=4,shrinkB=4,
                                  connectionstyle=f"arc3,rad={rad}",arrowstyle="-|>",mutation_scale=11,linewidth=1.1,color=color,zorder=2)
        if e["kind"] in {"observation","environment_idle"}:arrow.set_linestyle((0,(4,3)))
        ax.add_patch(arrow)
        operation=ops.get(e["id"]);name=operation["contract"].split(".")[-1] if operation else e["id"]
        name=textwrap.fill(name,19)
        checked=[keys[k] for k in e.get("semantic_constraints",[]) if k in keys]
        if checked:name+="\n["+", ".join(checked)+"]"
        if bad:name+="\nVIOLATION"
        lx,ly=(x+tx)/2,(y+ty)/2+0.13+offset*0.2
        if a==b:lx,ly=x,y+bh/2+0.38
        if args.direction=="TB":lx+=0.8;ly-=0.1
        ax.text(lx,ly,name,ha="center",va="bottom",fontsize=7.8,color=color,zorder=5,
                bbox={"facecolor":"white","edgecolor":"none","pad":1.5})
    y=footer-0.08
    for note in footnotes:
        fig.text(0.25/width,y/(height+footer),note,fontsize=7.4,va="top",linespacing=1.3)
        y-=0.18*(note.count("\n")+1)
    for path in outputs:
        with path.open("xb") as stream:
            fig.savefig(stream,format=path.suffix[1:].lower(),dpi=args.dpi)
    plt.close(fig)
    return {"configuration_ids":nodes,"edge_indices":edge_ids,"displayed_facts":shown_facts,
            "constraint_labels":keys,"edges":[{"index":i,**graph["edges"][i]} for i in edge_ids],
            "constraints":{keys[k]:constraints.get(k,{"id":k}) for k in used},
            "note":"Induced subgraph or one real directed path; no state merging, invented edges, or inferred constraints."}


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",type=Path,help="Saved S3 directory or transitions.json")
    p.add_argument("--composition",type=Path)
    p.add_argument("--output",type=Path,required=True,help="New .png or .pdf file")
    p.add_argument("--also-pdf",action="store_true",help="Write a vector PDF beside the PNG")
    choice=p.add_mutually_exclusive_group()
    choice.add_argument("--nodes",help="Comma-separated configuration indices; draw their induced subgraph")
    choice.add_argument("--path-to",type=int,help="One shortest directed path from the initial configuration")
    choice.add_argument("--center",type=int,help="Configuration whose predecessor/successor neighborhood to show")
    p.add_argument("--radius",type=int,default=1)
    p.add_argument("--facts",help="Comma-separated fact predicates to display")
    p.add_argument("--entities",help="Comma-separated substrings matching displayed fact arguments")
    p.add_argument("--max-facts",type=int,default=5)
    p.add_argument("--direction",choices=["LR","TB"],default="LR")
    p.add_argument("--dpi",type=int,default=300)
    p.add_argument("--title")
    args=p.parse_args(argv)
    try:
        if args.output.suffix.lower() not in {".png",".pdf"}:
            raise ValueError("output must end in .png or .pdf")
        if args.radius<0 or args.max_facts<1 or not 72<=args.dpi<=1200:
            raise ValueError("require radius >= 0, max-facts >= 1, and DPI between 72 and 1200")
        outputs=[args.output]
        if args.also_pdf and args.output.suffix.lower()==".png":outputs.append(args.output.with_suffix(".pdf"))
        sidecar=args.output.with_suffix(".figure.json")
        if any(f.exists() for f in outputs+[sidecar]):raise ValueError("output already exists; choose a new filename")
        graph_path=args.input/"transitions.json" if args.input.is_dir() else args.input
        composition=args.composition or (graph_path.with_name("composition.json") if graph_path.with_name("composition.json").is_file() else None)
        payload=build_payload(graph_path,composition)
        nodes=[int(n) for n in args.nodes.split(",")] if args.nodes else None
        selected,edges=select_graph(payload["graph"],nodes,args.path_to,args.center,args.radius)
        if len(selected)>30:raise ValueError("more than 30 configurations selected; select a smaller subgraph for a legible paper figure")
        args.facts=set(args.facts.split(",")) if args.facts else set()
        args.entities=args.entities.split(",") if args.entities else []
        args.output.parent.mkdir(parents=True,exist_ok=True)
        record=render(payload,selected,edges,args,outputs)
        record.update(source_graph=str(graph_path.resolve()),source_graph_sha256=hashlib.sha256(graph_path.read_bytes()).hexdigest(),
                      executable_ir_sha256=payload["graph"].get("executable_ir_sha256"),
                      selection={"nodes":nodes,"path_to":args.path_to,"center":args.center,"radius":args.radius},
                      display={"facts":sorted(args.facts),"entities":args.entities,"max_facts":args.max_facts,"dpi":args.dpi},
                      model_role=(payload["metadata"] or {}).get("mode"),complete=payload["graph"]["complete"])
        with sidecar.open("x",encoding="utf-8") as stream:json.dump(record,stream,ensure_ascii=False,indent=2);stream.write("\n")
    except (OSError,ValueError,KeyError,TypeError) as error:p.exit(1,f"S3 figure failed: {error}\n")
    print(json.dumps({"figures":[str(f.resolve()) for f in outputs],"provenance":str(sidecar.resolve()),"states":len(selected),"edges":len(edges)}))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
