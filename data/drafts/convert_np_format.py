"""Convert NP-format batches (<XX>_48_team_specs.json + <XX>_48_team_dialogues.json)
into main's nlp-quota-v3 per-scenario format.

Run from the repo root:
    python3 data/drafts/convert_np_format.py data/drafts/diya/DK_48_team_specs.json \
        data/drafts/diya/DK_48_team_dialogues.json --out data/drafts/diya

Writes <out>/scenarios/*.json, <out>/dataset-manifest.json, <out>/conversion_report.json.
Should-ask chats become ambiguity groups with one variant per reading (-H1, -H2),
like main's XX-AMB-01A/01C. Gold labels are recomputed from data/restaurants.json.
"""
import argparse, hashlib, json, os, sys
from pathlib import Path

TYPE = {"CLR": "clear", "AMB": "ambiguous_reference", "REV": "revision", "SUG": "suggestion_acceptance"}
SLOT = {"cuisine": "cuisine", "location": "location", "max_price": "max_price",
        "vegetarian": "vegetarian", "open_for_dinner": "dinner"}
CLAUDE_TEXT = "draft by Claude; generator=claude (kept under the team's mixed-generator decision)"


def text_source(batches):
    """Describe who wrote the dialogue text, from the batch settings."""
    gens = [b for b in batches if b.get("provider")]
    if gens and all(b["provider"] == "ollama" for b in gens):
        models = sorted({b["model"] for b in gens}); prompts = sorted({b.get("prompt_version") for b in gens})
        return (f"generated with {', '.join(models)} via Ollama (prompt {', '.join(prompts)}, seeds recorded, "
                f"digest {gens[0].get('model_digest', '')[:12]}); human-verified; generator=qwen"), "qwen"
    return CLAUDE_TEXT, "claude"


def price(p):
    """NP price object -> main's inclusive integer cap (prices are whole dollars)."""
    if isinstance(p, dict):
        return p["value"] if p.get("inclusive", True) else p["value"] - 1
    return p


def conv_slots(d):
    out = {}
    for k, v in d.items():
        if k not in SLOT:
            continue
        out[SLOT[k]] = price(v) if k == "max_price" else v
    return out


def matches(r, c):
    if c.get("cuisine") and r["cuisine"] != c["cuisine"]: return False
    if c.get("max_price") is not None and r["price_per_person"] > c["max_price"]: return False
    if c.get("location") and not r["near_" + c["location"]]: return False
    if c.get("vegetarian") and not r["vegetarian_options"]: return False
    if c.get("dinner") and not r["open_for_dinner"]: return False
    return True


def cands(db, c):
    return sorted(r["restaurant_id"] for r in db if matches(r, c))


def answers(goal):
    a = {}
    a["cuisine"] = f"{goal['cuisine']}, please." if "cuisine" in goal else "No preference on cuisine."
    a["max_price"] = f"No more than ${goal['max_price']} per person." if "max_price" in goal else "No budget limit."
    a["location"] = f"Near the {goal['location']}." if "location" in goal else "Anywhere is fine."
    a["vegetarian"] = "I need vegetarian options." if goal.get("vegetarian") else "No dietary restrictions."
    a["dinner"] = "It needs to be open for dinner." if goal.get("dinner") else "It doesn't need to be open for dinner."
    a["_unsupported"] = "I don't have a preference on that."
    a["_multi_question"] = "Sorry, one thing at a time - what did you want to know first?"
    return a


def describe(a):
    k = a["act"]
    if k == "state": return "states " + ", ".join(f"{SLOT.get(s, s)}={price(v) if s == 'max_price' else v}" for s, v in a["slots"].items())
    if k == "revise": return f"REVISES {SLOT.get(a['slot'], a['slot'])} -> {price(a['value']) if a['slot'] == 'max_price' else a['value']} (turn {a['target_turn']})"
    if k == "drop": return f"DROPS {SLOT.get(a['slot'], a['slot'])} (turn {a['target_turn']})"
    if k == "suggest": return f"PROPOSES {SLOT.get(a['slot'], a['slot'])}={price(a['value']) if a['slot'] == 'max_price' else a['value']}"
    if k == "accept": return f"ACCEPTS suggestion from turn {a['target_turn']}"
    if k in ("non_acceptance", "reject", "question_about_suggestion"): return f"{k.replace('_', ' ')} of turn {a['target_turn']} suggestion (not accepted)"
    if k == "ambiguous_reference": return f"'{a['expression']}' = {' or '.join(a['candidates'])} (UNRESOLVED {SLOT.get(a['slot'], a['slot'])})"
    if k == "mention_options": return f"mentions {a['slot']} options {a['options']}"
    if k == "ask_slot": return f"asks {SLOT.get(a['slot'], a['slot'])}"
    if k == "no_preference": return f"no preference on {SLOT.get(a['slot'], a['slot'])}"
    if k == "mention_context": return f"background only: {a.get('description', a.get('place', ''))}"
    return k.replace("_", " ")


def replay(plan):
    active, history, superseded, proposals, links, unresolved = {}, {}, [], {}, [], None
    for t in plan:
        for a in t["acts"]:
            k = a["act"]
            if k == "state":
                for s, v in conv_slots(a["slots"]).items():
                    active[s] = v; history[s] = t["turn"]
            elif k == "revise":
                s = SLOT[a["slot"]]; v = price(a["value"]) if a["slot"] == "max_price" else a["value"]
                if s in active:
                    superseded.append({"slot": s, "value": active[s], "turn": history.get(s), "superseded_at": t["turn"]})
                active[s] = v; history[s] = t["turn"]
                links.append({"relation": "revise", "source_turn": t["turn"], "target_turn": a["target_turn"], "slot": s})
            elif k == "drop":
                s = SLOT[a["slot"]]
                if s in active:
                    superseded.append({"slot": s, "value": active.pop(s), "turn": history.get(s), "superseded_at": t["turn"]})
                links.append({"relation": "revise", "source_turn": t["turn"], "target_turn": a["target_turn"], "slot": s})
            elif k == "suggest":
                proposals[t["turn"]] = a
            elif k == "accept":
                p = proposals.pop(a["target_turn"], None)
                if p and p["slot"] in SLOT:
                    s = SLOT[p["slot"]]; v = price(p["value"]) if p["slot"] == "max_price" else p["value"]
                    if s in active and active[s] != v:
                        superseded.append({"slot": s, "value": active[s], "turn": history.get(s), "superseded_at": t["turn"]})
                    active[s] = v; history[s] = t["turn"]
                links.append({"relation": "confirm", "source_turn": t["turn"], "target_turn": a["target_turn"]})
            elif k == "ambiguous_reference":
                unresolved = (t["turn"], a)
    not_acc = []
    for turn, p in sorted(proposals.items()):
        if p["slot"] in SLOT:
            s = SLOT[p["slot"]]; v = price(p["value"]) if p["slot"] == "max_price" else p["value"]
            not_acc.append({"slot": s, "value": v, "turn": turn, "status": "not accepted"})
    return active, superseded, not_acc, links, unresolved


def convert(specs, dias, db, author, tsource=CLAUDE_TEXT, generator="claude"):
    out, groups, report = [], [], {"kept": [], "skipped": [], "notes": []}
    for sp in specs:
        sid = sp["scenario_id"]
        if sp["intended_decision"] not in ("ASK", "RECOMMEND"):
            report["skipped"].append({"scenario": sid, "reason": f"decision {sp['intended_decision']} is not ASK/RECOMMEND"})
            continue
        if any(a["act"] == "suggest" and a["slot"] not in SLOT for t in sp["turn_plan"] for a in t["acts"]):
            report["skipped"].append({"scenario": sid, "reason": "suggests a specific restaurant (not a schema slot)"})
            continue
        turns = [{"turn": t["turn"], "speaker": "assistant" if t["speaker"] == "bot" else "user", "text": t["text"]}
                 for t in dias[sid]["dialogue_prefix"]]
        plan = sp["turn_plan"]
        active, superseded, not_acc, links, unres = replay(plan)
        hidden_full = conv_slots(sp["hidden_user_goal"])
        # boundary note: 'under $X' marked inclusive with a restaurant priced exactly X
        mp = sp["hidden_user_goal"].get("max_price")
        if isinstance(mp, dict) and mp["wording"] == "under" and mp["inclusive"]:
            at = [r["restaurant_id"] for r in db if r["price_per_person"] == mp["value"] and r["restaurant_id"] in cands(db, hidden_full)]
            if at:
                report["notes"].append({"scenario": sid, "note": f"text says 'under ${mp['value']}' but key includes {at} priced exactly ${mp['value']}"})
        flags = list(sp.get("flags", []))
        if sp.get("notes") and "cheapest" in (sp.get("notes") or "").lower():
            flags.append("Asks for the cheapest place; the scorer accepts any restaurant in the success set.")
        state = {"at_turn": len(turns), "active": dict(active), "superseded": superseded,
                 "proposed_not_accepted": not_acc, "unresolved": []}
        base = dict(scenario_type=TYPE[sp["scenario_type"]], template_family_id=sp["template_family_id"],
                    contrast_note=(sp.get("notes") or "") + ((" Trap: " + sp["trap"]) if sp.get("trap") else ""),
                    turn_plan=[{"turn": t["turn"], "speaker": "assistant" if t["speaker"] == "bot" else "user",
                                "act": ("assistant " if t["speaker"] == "bot" else "user ") + "; ".join(describe(a) for a in t["acts"])}
                               for t in plan],
                    gold_relation_links=links, flags_for_team=flags)
        trap = None
        if not_acc:
            wrong = set(cands(db, {**active, not_acc[0]["slot"]: not_acc[0]["value"]}))
            ok = set(cands(db, active if not unres else hidden_full))
            if wrong and not (wrong & ok):
                trap = True
        info = {"generator": generator, "converted_from": sid, "source_format": "NP-format specs/dialogues", "original_decision": sp["intended_decision"]}
        if trap: info["suggestion_trap"] = True
        if unres:
            uturn, a = unres
            slot = SLOT[a["slot"]]
            interp = [{slot: c} for c in a["candidates"]]
            active.pop(slot, None); state["active"] = dict(active)
            state["unresolved"] = [{"slot": slot, "turn": uturn, "expression": a["expression"], "interpretations": interp}]
            sets = [set(cands(db, {**active, **i})) for i in interp]
            shared = sorted(set.intersection(*sets))
            if shared:   # does-not-matter: one scenario
                variants = [(sid, hidden_full)]
                decision = {"should_ask": False, "necessary_question": None, "any_other_question_is_unnecessary": True}
                req = []
            else:        # should-ask: one variant per reading
                variants = [(f"{sid}-H{i}", {**active, **interp[i - 1]}) for i in range(1, len(interp) + 1)]
                decision = {"should_ask": True, "necessary_question": f"{slot}@t{uturn}", "any_other_question_is_unnecessary": True}
                req = [slot]
                info["original_hidden"] = {slot: hidden_full.get(slot)}
        else:
            variants = [(sid, dict(active))]
            decision = {"should_ask": False, "necessary_question": None, "any_other_question_is_unnecessary": True}
            req = []
        ids = []
        for vid, goal in variants:
            ev = dict(base)
            ev["variant"] = (sid.rsplit("-", 1)[-1] if sid.rsplit("-", 1)[-1] in ("A", "B") else "") + (vid[len(sid):] if vid != sid else "")
            ev["hidden_user_goal"] = goal
            ev["predefined_clarification_answers"] = answers(goal)
            ev["gold_dialogue_state"] = state
            ev["gold_decision"] = decision
            if sp.get("pair_id"):
                ev["contrast_pair_id"] = sp["pair_id"]
            if decision["should_ask"]:
                ev["ambiguity_pair_id"] = f"{sid}-hidden-target"
            ev["draft_info"] = info
            out.append({"scenario_id": vid, "author": author, "text_source": tsource,
                        "model_visible": {"dialogue_prefix": turns, "restaurant_database": "restaurants.json"},
                        "evaluation_only": ev})
            ids.append(vid)
        groups.append({"group_id": sid, "scenario_ids": ids, "required_slots": req})
        report["kept"].append(sid)
    return out, groups, report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("specs"); ap.add_argument("dialogues")
    ap.add_argument("--out", required=True)
    ap.add_argument("--db", default=os.path.join("data", "restaurants.json"))
    args = ap.parse_args()
    db = json.load(open(args.db, encoding="utf-8"))
    specs = json.load(open(args.specs, encoding="utf-8"))
    dfile = json.load(open(args.dialogues, encoding="utf-8"))
    dias = dfile["dialogues"]
    tsource, generator = text_source(dfile.get("batches", []))
    author = specs[0]["scenario_id"].split("-")[0]
    scs, groups, report = convert(specs, dias, db, author, tsource, generator)
    outdir = Path(args.out) / "scenarios"
    outdir.mkdir(parents=True, exist_ok=True)
    for sc in scs:
        (outdir / f"{sc['scenario_id']}.json").write_text(json.dumps(sc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    dbhash = "sha256:" + hashlib.sha256(Path(args.db).read_bytes()).hexdigest()
    manifest = {"dataset_id": f"{author.lower()}-drafts-v1",
                "purpose": f"{author} draft scenarios converted from NP format to nlp-quota-v3; dialogue text generator: {generator}.",
                "generator": generator,
                "scenario_count": len(scs), "catalog_count": len(db), "groups": groups, "database_version": dbhash}
    Path(args.out, "dataset-manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    report.update(source_scenarios=len(specs), kept_scenarios=len(report["kept"]), output_files=len(scs))
    Path(args.out, "conversion_report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(f"{author} [{generator}]: {len(specs)} source -> {len(scs)} files in {len(groups)} groups; skipped {len(report['skipped'])}; notes {len(report['notes'])}")


if __name__ == "__main__":
    main()
