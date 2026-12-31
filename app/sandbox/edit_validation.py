"""Shared checks for workspace edits and content-free audit fields."""

UNCHANGED_EDIT = "新旧文本完全一致，未写入文件。请跳过此项，确需修改时先核对原文。"


def unchanged_edit(old, new):
    return isinstance(old, str) and old == new


def edit_summary(name, args):
    if not isinstance(args, dict):
        return {}
    if name == "edit_file":
        return {"old_equals_new": unchanged_edit(args.get("old_string"), args.get("new_string"))}
    if name == "batch_edit_file" and isinstance(args.get("edits"), list):
        return {"unchanged_edit_count": sum(
            unchanged_edit(item.get("old_string"), item.get("new_string"))
            for item in args["edits"] if isinstance(item, dict)
        )}
    return {}
