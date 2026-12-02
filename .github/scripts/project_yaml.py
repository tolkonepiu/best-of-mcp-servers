"""Shared validation and text-preserving edits for project YAML."""

import re

import yaml


def validate_node(node):
    if isinstance(node, yaml.MappingNode):
        keys = set()
        for key, value in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.tag != "tag:yaml.org,2002:str":
                raise ValueError("YAML mapping keys must be strings")
            if key.value in keys:
                raise ValueError(f"Duplicate YAML key: {key.value}")
            keys.add(key.value)
            validate_node(value)
    elif isinstance(node, yaml.SequenceNode):
        for value in node.value:
            validate_node(value)


def content_end(node):
    """Mapping end marks include following comments; use the last scalar instead."""
    if isinstance(node, yaml.MappingNode):
        return max(content_end(child) for pair in node.value for child in pair)
    if isinstance(node, yaml.SequenceNode) and node.value:
        return max(content_end(child) for child in node.value)
    return node.end_mark.index


def project_document(original):
    text = original.decode("utf-8")
    if any(isinstance(token, (yaml.tokens.AnchorToken, yaml.tokens.AliasToken))
           for token in yaml.scan(text)):
        raise ValueError("YAML anchors and aliases are not supported")
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    if not isinstance(root, yaml.MappingNode):
        raise ValueError("YAML root must be a mapping")
    validate_node(root)
    data = yaml.safe_load(text)
    projects = dict((key.value, value) for key, value in root.value).get("projects")
    if not isinstance(projects, yaml.SequenceNode):
        raise ValueError("YAML projects must be a list")
    if projects.flow_style and projects.value:
        raise ValueError("YAML projects must use a block list")

    for index, node in enumerate(projects.value):
        if not isinstance(node, yaml.MappingNode) or node.flow_style:
            raise ValueError("YAML projects must contain block mappings")
        project = data["projects"][index]
        for field in ("github_id", "name"):
            if field in project and (
                not isinstance(project[field], str) or not project[field].strip()
            ):
                raise ValueError(f"YAML {field} must be a nonempty string")
    return text, data, projects


def removed_entries(text, data, projects, removed):
    spans = []
    for index, node in enumerate(projects.value):
        if index not in removed:
            continue
        start = text.rfind("\n", 0, node.start_mark.index) + 1
        if not re.fullmatch(r" *- +", text[start:node.start_mark.index]):
            raise ValueError("Project list item must start on its own line")
        end = content_end(node)
        if end and text[end - 1] != "\n":
            newline = text.find("\n", end)
            end = len(text) if newline == -1 else newline + 1
        spans.append((start, end))

    updated = text
    for start, end in reversed(spans):
        updated = updated[:start] + updated[end:]
    if spans and len(spans) == len(projects.value):
        start = spans[0][0]
        indent = projects.start_mark.column
        newline = "\r\n" if "\r\n" in text else "\n"
        updated = updated[:start] + " " * indent + "[]" + newline + updated[start:]
    expected = [project for index, project in enumerate(data["projects"])
                if index not in removed]
    expected_data = dict(data, projects=expected)
    if yaml.safe_load(updated) != expected_data:
        raise ValueError("YAML range removal changed retained data")
    return updated.encode("utf-8"), len(spans)
