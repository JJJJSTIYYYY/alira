"""YAML parsing rules shared by module and installation manifests."""

import yaml


class ManifestLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate mapping keys instead of silently overwriting."""

    def construct_mapping(self, node, deep=False):
        """Construct a safe mapping and reject a key count reduced by duplicate keys."""
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise yaml.constructor.ConstructorError(
                None, None, "Duplicate manifest key", node.start_mark
            )
        return mapping
