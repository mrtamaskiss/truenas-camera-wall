#!/usr/bin/env python3
"""Preserve labwc settings and lower new camera windows until video is ready."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET


def add_window_rule(root):
    namespace = root.tag.split("}")[0] + "}" if "}" in root.tag else ""
    if namespace:
        ET.register_namespace("", namespace[1:-1])
    tag = lambda name: namespace + name
    rules = root.find(tag("windowRules"))
    if rules is None:
        rules = ET.SubElement(root, tag("windowRules"))
    for rule in rules.findall(tag("windowRule")):
        if rule.get("title") == "Camwall-*":
            if any(action.get("name") == "Lower" for action in rule.findall(tag("action"))):
                return False
    rule = ET.SubElement(rules, tag("windowRule"), {"title": "Camwall-*"})
    ET.SubElement(rule, tag("action"), {"name": "Lower"})
    return True


def tile_geometry(size, video_aspect=16 / 9):
    """Four 16:9 tiles packed at the top; the band below is the strip."""
    width, height = size
    tile_width = width // 2
    tile_height = min(height // 2, round(tile_width / video_aspect))
    return [(column * tile_width, row * tile_height, tile_width, tile_height)
            for row in (0, 1) for column in (0, 1)]


def set_rule(root, attributes, actions):
    """Replace every rule with this title by exactly one rule; True if changed."""
    namespace = root.tag.split("}")[0] + "}" if "}" in root.tag else ""
    if namespace:
        ET.register_namespace("", namespace[1:-1])
    rules = root.find(namespace + "windowRules")
    if rules is None:
        rules = ET.SubElement(root, namespace + "windowRules")
    matches = [rule for rule in rules.findall(namespace + "windowRule")
               if rule.get("title") == attributes["title"]]
    if (len(matches) == 1 and matches[0].attrib == attributes
            and [item.attrib for item in matches[0]] == actions):
        return False
    for rule in matches:
        rules.remove(rule)
    rule = ET.SubElement(rules, namespace + "windowRule", attributes)
    for action in actions:
        ET.SubElement(rule, namespace + "action", action)
    return True


def add_grid_rules(root, output, size=(1280, 800), origin=(0, 0)):
    changed = False
    for index, (x, y, width, height) in enumerate(tile_geometry(size), 1):
        attributes = {"title": f"CamwallGrid-{index}", "serverDecoration": "no"}
        # Keep Lower last: reconnecting tiles map behind a zoomed camera.
        actions = [{"name": "MoveToOutput", "output": output},
                   {"name": "ResizeTo", "width": str(width), "height": str(height)},
                   {"name": "MoveTo", "x": str(origin[0] + x), "y": str(origin[1] + y)},
                   {"name": "Lower"}]
        changed |= set_rule(root, attributes, actions)
    return changed


def parse_size(value):
    width, _, height = value.partition("x")
    return int(width), int(height)


def main():
    arguments = argparse.ArgumentParser()
    arguments.add_argument("--grid-output", help="Install four grid rules on this named Wayland output")
    arguments.add_argument("--grid-size", type=parse_size, default=(1280, 800),
                           help="Logical size of the grid output, WIDTHxHEIGHT (default 1280x800)")
    options = arguments.parse_args()
    path = Path.home() / ".config/labwc/rc.xml"
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    # Use the system configuration as a base when no user configuration exists.
    source = path if path.exists() else Path("/etc/xdg/labwc/rc.xml")
    tree = ET.parse(source, parser=parser) if source.exists() else ET.ElementTree(ET.Element("labwc_config"))
    changed = add_window_rule(tree.getroot())
    if options.grid_output:
        changed |= add_grid_rules(tree.getroot(), options.grid_output, options.grid_size)
    if changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            backup = path.with_name(f"rc.xml.before-camwall-{time.time_ns()}")
            shutil.copy2(path, backup)
            print(f"labwc backup: {backup}")
        temporary = path.with_suffix(".camwall.tmp")
        tree.write(temporary, encoding="utf-8", xml_declaration=True)
        temporary.replace(path)
    processes = subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "labwc"],
                               capture_output=True, text=True)
    for pid in processes.stdout.split():
        subprocess.run(["labwc", "--reconfigure"], check=True,
                       env={**os.environ, "LABWC_PID": pid})
    print("labwc camera window rule installed.")


if __name__ == "__main__":
    main()
