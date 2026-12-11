# create a misp object for rule rulezet-metadata + relationship with rule-object
import json
import re
from pymisp import MISPEvent, MISPObject
from ...rule import rule_core as RuleModel
from ...attack.attack_core import get_techniques_for_rule
from ..object_templates import load_object_template


def rule_git_file_url(rule):
    """Full URL of the rule's file on its Git host, built like the source button
    of the rule page (detail_rule.html githubBlobUrl): the MISP 'github-path'
    attribute is a link and must be a valid URL, never a bare repo path."""
    path = (rule.github_path or '').strip()
    if not path:
        return None
    if path.lower().startswith(('http://', 'https://')):
        return path
    marker = 'Rules_Github/'
    if marker in path:   # stored as the local clone path: drop <owner>/<repo[--branch]>
        path = '/'.join(path.split(marker, 1)[1].split('/')[2:])
    from app.features.rule.issue_report import blob_url
    return blob_url(rule.source, path, getattr(rule, 'branch', None),
                    getattr(rule, 'git_provider', None))

#############################################
#   Get rule in MISP Object or MISP Event   #
#############################################


_HEX_COLOUR = re.compile(r'^#[0-9A-Fa-f]{6}$')


def misp_tag_kwargs(tag) -> dict:
    """MISP Tag fields for a Rulezet Tag: name, its uuid when it comes from a
    taxonomy/galaxy, and its colour — MISP's own Tag `colour` (what MISP and
    the Pivotick graph use to paint the tag chip)."""
    kwargs = {'name': tag.name}
    if getattr(tag, 'external_id', None):
        kwargs['uuid'] = tag.external_id
    colour = (getattr(tag, 'color', None) or '').strip()
    if _HEX_COLOUR.match(colour):
        kwargs['colour'] = colour
    return kwargs

def cve_list(raw) -> list:
    """The CVE ids stored in rule.cve_id (a JSON list of strings), as a list
    of non-empty strings — [] when the stored value is anything else."""
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(values, list):
        return []
    return [v.strip() for v in values if isinstance(v, str) and v.strip()]


def get_rule_misp_object(rule_id: int):
    event = get_rule_misp_object_base(rule_id)
    event = json.loads(event.to_json())
    return {key: value for key, value in event.items() if key == "Object"}

def get_rule_misp_event_object(rule_id: int):
    """Same as get_rule_misp_event but returns the live MISPEvent instance
    instead of its .to_json()'d dict — needed to push it to a remote MISP
    server without a lossy JSON round-trip (see misp_connector_core.py)."""
    rule_ = RuleModel.get_rule(rule_id)
    if not rule_:
        return None
    event = get_rule_misp_object_base(rule_id)

    if len(event.objects) < 2:
        return event

    rule_object = event.objects[1]

    for value in cve_list(rule_.cve_id):
        attribute = event.add_attribute('vulnerability', value)
        rule_object.add_reference(attribute.uuid, 'related-to')

    tags = RuleModel.get_tags_for_rule(rule_id)
    if tags:
        for tag in tags:
            event.add_tag(**misp_tag_kwargs(tag))

    return event

def get_rule_misp_event(rule_id: int):
    event = get_rule_misp_event_object(rule_id)
    if event is None:
        return None
    return json.loads(event.to_json())


#######################################
#   MISP object : rulezet-metadata    #
#######################################

def create_rulezet_metadata_misp_object(rule_id: int) -> MISPObject:
    """
    Specific mapper for Rulezet metadata based on the 'rulezet-metadata' object template.
    """
    misp_object = MISPObject(name='rulezet-metadata', misp_objects_template_custom=load_object_template('rulezet-metadata'))

    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return None

    # Required fields
    misp_object.add_attribute('title', rule.title)
    misp_object.add_attribute('uuid', value=rule.uuid)

    # Optional fields
    if rule.version:
        misp_object.add_attribute('version', value=rule.version)

    if rule.format:
        misp_object.add_attribute('format', value=rule.format)

    if rule.license:
        misp_object.add_attribute('license', value=rule.license)

    if rule.description:
        misp_object.add_attribute('description', value=rule.description)

    if rule.source:
        misp_object.add_attribute('source', value=rule.source)

    if rule.author:
        misp_object.add_attribute('author', value=rule.author)

    if rule.original_uuid:
        misp_object.add_attribute('original-uuid', value=rule.original_uuid)

    if rule.user_id:
        misp_object.add_attribute('user-id', value=str(rule.user_id))

    if rule.creation_date:
        misp_object.add_attribute('creation-date', value=rule.creation_date)

    if rule.last_modif:
        misp_object.add_attribute('last-modif', value=rule.last_modif)

    if rule.vote_up is not None:
        misp_object.add_attribute('vote-up', value=rule.vote_up)

    if rule.vote_down is not None:
        misp_object.add_attribute('vote-down', value=rule.vote_down)

    # if rule.to_string:
    #     misp_object.add_attribute('to-string', value=rule.to_string)

    github_url = rule_git_file_url(rule)
    if github_url:
        misp_object.add_attribute('github-path', value=github_url)

    # cve_id stored as comma-separated string → multiple attributes
    for cve in cve_list(rule.cve_id):
        misp_object.add_attribute('cve-id', value=cve)

    # references (from the rule's text + added by hand) and the rule's other metadata
    for ref in rule.all_references:
        is_url = ref.lower().startswith(('http://', 'https://'))
        misp_object.add_attribute('reference' if is_url else 'reference-text', value=ref)
    for key, value in (rule.extra_metadata or {}).items():
        for v in (value if isinstance(value, list) else [value]):
            misp_object.add_attribute('extra-metadata', value=f'{key}: {v}')

    # ATT&CK techniques used by this rule → multiple attributes, same pattern as cve-id
    for technique in get_techniques_for_rule(rule_id):
        technique_id = technique.get('technique_id')
        if technique_id:
            misp_object.add_attribute('attack-id', value=technique_id)

    return misp_object


############################
#   Rulezet  relationship  #
############################


def get_rule_misp_object_base(rule_id: int):
    """Get a MISP object for a specific rule, including metadata and content."""

    event = MISPEvent()
    rule_ = RuleModel.get_rule(rule_id)
    event.info = f"Rule {rule_id} - {rule_.title}" if rule_ else f"Rule {rule_id}"

    metadata = create_rulezet_metadata_misp_object(rule_id)
    content  = content_convert_to_misp_object(rule_id)

    if not isinstance(metadata, MISPObject) or not isinstance(content, MISPObject):
        return event

    metadata_object_rule = event.add_object(metadata)
    content_object_rule  = event.add_object(content)
    metadata_object_rule.add_reference(content_object_rule.uuid, 'related-to')

    return event

####################################
#   Rulezet base object  content   #
####################################


def content_convert_to_misp_object(rule_id: int) -> MISPObject | None:
    """
    Convert a rule into a MISP object with validation.
    """
    try:
        rule = RuleModel.get_rule(rule_id)
        if not rule:    
            return None

        fmt = rule.format.lower() if rule.format else ""

        if fmt == "yara":
            misp_object = create_yara_misp_object(rule)
        elif fmt == "sigma":
            misp_object = create_sigma_misp_object(rule)
        elif fmt == "suricata":
            misp_object = create_suricata_misp_object(rule)
        elif fmt == "wazuh":
            misp_object = create_wazuh_misp_object(rule)
        elif fmt == "nse":
            misp_object = create_nse_misp_object(rule)
        elif fmt == "crs":
            misp_object = create_crs_misp_object(rule)            


        elif fmt == "nova":
            misp_object = create_nova_misp_object(rule)
        elif fmt == "splunk":
            misp_object = create_splunk_misp_object(rule)
        elif fmt == "elastic":
            misp_object = create_elastic_misp_object(rule)
        elif fmt == "kql":
            misp_object = create_kql_analytics_misp_object(rule)
        elif fmt == "kunai":
            misp_object = create_kunai_misp_object(rule)
        else:
            # Generic fallback
            misp_object = MISPObject(name=fmt, ignore_warning=True)
            if rule.to_string:
                misp_object.add_attribute(fmt, value=rule.to_string)


        return misp_object

    except Exception as e:
        return None

def create_yara_misp_object(rule) -> MISPObject:
    """
    Specific mapper for YARA rules to match the MISP 'yara' object template.
    """
    try:
        misp_object = MISPObject(name='yara', ignore_warning=False)
        misp_object['meta-category'] = "misc"

        if rule.to_string:
            misp_object.add_attribute('yara', value=rule.to_string)

        if rule.title:
            misp_object.add_attribute('yara-rule-name', value=rule.title)

        return misp_object
    except Exception:
        return None

def create_sigma_misp_object(rule) -> MISPObject:
    """
    Specific mapper for Sigma rules based on the 'sigma' object template.
    """
    misp_object = MISPObject(name='sigma', ignore_warning=False)
    # "meta-category": "misc",
    misp_object['meta-category'] = "misc"

    if rule.to_string:
        misp_object.add_attribute(
            'sigma', 
            value=rule.to_string, 
            type='sigma', 
            to_ids=True
        )

    if rule.title:
        misp_object.add_attribute(
            'sigma-rule-name', 
            value=rule.title, 
            type='text'
        )

    return misp_object

def create_suricata_misp_object(rule) -> MISPObject:
    """
    Specific mapper for Suricata rules based on the 'suricata' object template.
    """
    misp_object = MISPObject(name='suricata', ignore_warning=False)
    # "meta-category": "network",
    misp_object['meta-category'] = "network"

    if rule.to_string:
        misp_object.add_attribute(
            'suricata', 
            value=rule.to_string, 
            type='snort', 
            to_ids=True
        )

    if rule.source:
        misp_object.add_attribute(
            'ref', 
            value=rule.source, 
            type='link'
        )

    return misp_object

def create_nse_misp_object(rule) -> MISPObject:
    """
    Specific mapper for Nmap NSE scripts based on the 'nse' object template.
    """
    misp_object = MISPObject(name='nse', ignore_warning=False)

    misp_object['meta-category'] = "network"

    misp_object.uuid = rule.uuid

    if rule.to_string:
        misp_object.add_attribute(
            'nse', 
            value=rule.to_string, 
            type='text'
        )


    if rule.title:
        misp_object.add_attribute(
            'nse-script-name', 
            value=rule.title, 
            type='text'
        )

    return misp_object
def create_wazuh_misp_object(rule) -> MISPObject:
    """
    Specific mapper for Wazuh rules based on the 'wazuh-rule' object template.
    """
    
    misp_object = MISPObject(name='wazuh-rule', ignore_warning=False)

    misp_object['meta-category'] = "misc"

    if rule.to_string:
        misp_object.add_attribute(
            'wazuh-rule', 
            value=rule.to_string, 
            type='text'
        )

    if rule.title:
        misp_object.add_attribute(
            'rule-id', 
            value=rule.title, 
            type='text'
        )

    return misp_object

def create_crs_misp_object(rule) -> MISPObject:
    """
    Specific mapper for OWASP CRS (WAF) rules based on the 'owasp-crs-rule' template.
    """
    misp_object = MISPObject(name='owasp-crs-rule' ,ignore_warning=False)
    
    misp_object['meta-category'] = 'network'

    if rule.title:
        misp_object.add_attribute('rule-id', value=rule.title, type='text')
    
    if rule.to_string:
        misp_object.add_attribute('raw-rule', value=rule.to_string, type='text')

    return misp_object

def create_splunk_misp_object(rule) -> MISPObject:
    """
    Specific mapper for Splunk Security Content (ESCU) detections, based on
    the 'splunk-rule' object template (MISP/misp-objects#529). Not yet
    bundled with pymisp's own misp-objects data at the time this was
    written, hence misp_objects_template_custom like rulezet-metadata.
    """
    misp_object = MISPObject(name='splunk-rule', misp_objects_template_custom=load_object_template('splunk-rule'))
    misp_object['meta-category'] = "misc"

    if rule.to_string:
        misp_object.add_attribute('spl', value=rule.to_string, type='text')

    if rule.title:
        misp_object.add_attribute('rule-name', value=rule.title, type='text')

    return misp_object

def create_elastic_misp_object(rule) -> MISPObject:
    """
    Specific mapper for Elastic Security detection rules, based on the
    'elastic-detection-rule' object template (MISP/misp-objects#529). Not
    yet bundled with pymisp's own misp-objects data at the time this was
    written, hence misp_objects_template_custom like rulezet-metadata.
    """
    misp_object = MISPObject(name='elastic-detection-rule', misp_objects_template_custom=load_object_template('elastic-detection-rule'))
    misp_object['meta-category'] = "misc"

    if rule.to_string:
        misp_object.add_attribute('query', value=rule.to_string, type='text')

    if rule.title:
        misp_object.add_attribute('rule-name', value=rule.title, type='text')

    return misp_object

def create_kql_analytics_misp_object(rule) -> MISPObject:
    """
    Specific mapper for Microsoft Sentinel/Defender XDR KQL analytics
    rules, based on the 'kql-analytics-rule' object template
    (MISP/misp-objects#529). Not yet bundled with pymisp's own
    misp-objects data at the time this was written, hence
    misp_objects_template_custom like rulezet-metadata.
    """
    misp_object = MISPObject(name='kql-analytics-rule', misp_objects_template_custom=load_object_template('kql-analytics-rule'))
    misp_object['meta-category'] = "misc"

    if rule.to_string:
        misp_object.add_attribute('query', value=rule.to_string, type='text')

    if rule.title:
        misp_object.add_attribute('rule-name', value=rule.title, type='text')

    return misp_object

def create_kunai_misp_object(rule) -> MISPObject:
    """
    Specific mapper for Kunai (YAML-based EDR) rules, based on the
    'kunai-rule' object template (MISP/misp-objects#530). Not yet bundled
    with pymisp's own misp-objects data at the time this was written,
    hence misp_objects_template_custom like rulezet-metadata.
    """
    misp_object = MISPObject(name='kunai-rule', misp_objects_template_custom=load_object_template('kunai-rule'))
    misp_object['meta-category'] = "misc"

    if rule.to_string:
        misp_object.add_attribute('kunai', value=rule.to_string, type='text')

    if rule.title:
        misp_object.add_attribute('rule-name', value=rule.title, type='text')

    return misp_object

def create_nova_misp_object(rule) -> MISPObject:
    """
    Specific mapper for NOVA prompt detection rules based on the 'nova-rule' template.
    """

    misp_object = MISPObject(name='nova-rule', ignore_warning=False)

    #   "meta-category": "detection"
    misp_object['meta-category'] = "detection"

    if rule.to_string:
        misp_object.add_attribute('raw-rule', value=rule.to_string, type='text')


    if rule.title:
        misp_object.add_attribute('rule-name', value=rule.title, type='text')

    return misp_object