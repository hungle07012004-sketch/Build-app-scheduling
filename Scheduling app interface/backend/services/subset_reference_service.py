"""Match prepared on-time witnesses by exact jobs, deadlines and physical input."""
import hashlib
import json


def input_signature(data):
    from backend.services.algorithms.grouped_lns_adapter import model_version
    # Exclude UI/provenance metadata and the reference catalog itself. Keep every
    # input table and explicit planning bounds; a matching count is insufficient.
    payload={k:v for k,v in data.items() if k not in ('metadata','station_master','station_windows')}
    for key in ('jobs','job_operations','precedence','oil_cycles'):
        payload[key]=sorted(payload[key],key=lambda row:json.dumps(row,sort_keys=True,separators=(',',':')))
    payload['planning']={k:data['metadata'].get(k) for k in
        ('schema_version','origin_datetime','horizon_start_min','horizon_end_min',
         'horizon_start_datetime','horizon_end_datetime','working_calendar_policy',
         'setup_requires_predecessor_2c_clear','batching_model','oil_model','pre_final_streaming')}
    payload['decoder_version']=model_version()
    return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def attach_prepared_reference(data, source):
    catalog=source.get('metadata',{}).get('subset_on_time_references',{})
    if not catalog:
        return data
    entry=catalog.get(input_signature(data))
    if entry:
        data['metadata']['on_time_reference']=dict(entry)
        data['metadata'].pop('on_time_reference_disabled',None)
        data['metadata']['on_time_reference_selection']=dict(
            kind='PREPARED_EXACT_SUBSET',jobs=len(data['jobs']),input_signature=entry['input_signature'])
    return data
