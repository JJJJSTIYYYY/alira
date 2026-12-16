"""Safe YAML loading with unique mapping keys."""

from typing import Any

import yaml


class UniqueKeySafeLoader(yaml.SafeLoader):
    """Load safe YAML while rejecting duplicate keys in any mapping.

    Use with ``yaml.load(stream, Loader=UniqueKeySafeLoader)``. Duplicate keys
    raise yaml.constructor.ConstructorError instead of overwriting earlier values.
    """

    def construct_mapping(
        self, node: yaml.nodes.MappingNode, deep: bool = False
    ) -> dict[Any, Any]:
        """Construct a mapping, raising ConstructorError for duplicate keys."""
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise yaml.constructor.ConstructorError(
                None, None, "Duplicate YAML mapping key", node.start_mark
            )
        return mapping
