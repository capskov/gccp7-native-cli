"""Collect fee migration evidence using the existing read-only bridge operations only."""
from .native_estimate_review import require, check_view, scope, money
from .native_investment_review import investment_summary
from .native_measure_edit import HEADERS, TRIAL_HEADERS, measure_rows
from .native_readonly import table_content, verify_selected_unit

INSERT = ('Measure_Insert','Measure_InsertSub','Measure_InsertMeasureItem',
          'Measure_InsertTitle','GPS_CSXMAddExtra')


def measure_context(frame):
    tables = [t for t in frame['tables'] if t['headers'] in (HEADERS,TRIAL_HEADERS)]
    require(len(tables)==1, 'Require exact measures table')
    t, = tables
    rows = measure_rows(frame,trial18=t['headers']==TRIAL_HEADERS)
    current = t.get('current') or {}
    require(isinstance(current,dict),'Invalid current measure context')
    path = current.get('row_path_session_only')
    selected = current.get('verified') is True and path in rows and current.get('values')==rows[path]
    chain = []
    if selected:
        node = path
        while node:
            require(node in rows,'Measure ancestor missing')
            chain.append(rows[node][2])
            node = node.rpartition('/')[0]
    chain.reverse()
    actions = {}
    for item in frame['navigation_inventory']['actions']:
        name = item['name']
        if item['owner_class']=='GBEMeasureGridFrame' and name in INSERT:
            require(name not in actions and type(item['enabled']) is bool,'Ambiguous measure action')
            actions[name] = dict(text=item['text'],enabled=item['enabled'])
    other = [p for p,row in rows.items() if row[2]=='其他总价措施' and p.count('/')==2]
    require(len(other)==1 and rows['/0'][2]=='措施项目','Other measure group missing or ambiguous')
    return dict(selection=chain,selected_path=path if selected else None,columns=len(t['headers']),
                selected_in_other=selected and (path==other[0] or path.startswith(other[0]+'/')),
                other_path=other[0],actions=actions,authorizes_insert=False)


def supported_scope(paths, fmt):
    require(1 <= len(paths) <= 2 and all(len(path) == 3 for path in paths)
            and len({tuple(path) for path in paths}) == len(paths)
            and all(path[:-1] == paths[0][:-1] and path[0] == fmt['description'] for path in paths),
            'Fee collection needs one parent and one or two distinct units')


def collect(bridge, observe, verify, ctx, fmt, result):
    paths = [u['path'] for u in result['observations']]
    supported_scope(paths, fmt)
    path = paths[0]
    root = path[:1]
    require(len(bridge.records)+15+6*(len(paths)-1)<=48, 'Not enough read-only calls for fee collection')

    def safe(r):
        require(r['status']=='observed' and r['pid']==ctx.pid and r['created_filetime']==ctx.created_filetime
                and r['business_dispatches']==0 and r['callback_on_app_thread'] is True
                and not r.get('active_menu_actions'), 'Unsafe or stale fee observation')

    def navigate(target, tab=''):
        verify()
        nav = bridge.call('read.navigate',expected_target=dict(unit_path=[] if tab else target,tab=tab,ribbon=''))
        safe(nav)
        require(nav.get('application_selection_changed') is True and
                (nav.get('selected_tab')==tab if tab else nav.get('selected_path')==target),
                'Cannot verify selected fee view')
        frame = observe(None)['capture']
        safe(frame)
        verify_selected_unit(frame,target)
        if tab:
            check_view(frame,target,tab)
        return frame

    before = result['observations'][0]['budget']
    measures = navigate(path,'措施项目')
    context = measure_context(measures)
    siblings = []
    for obs in result['observations'][1:]:
        target = obs['path']
        second = observe(target)['capture']
        safe(second)
        check_view(second,target,'预算书')
        require(scope(second)==[target,path] and table_content(second)==table_content(obs['budget']),
                'Sibling budget changed before measure review')
        detail = navigate(target,'措施项目')
        siblings.append(dict(path=target,measures=detail,measure_context=measure_context(detail)))
    at_root = navigate(root)
    for label in ('建设其他费','概算汇总'):
        tabs = [t for t in at_root['navigation_inventory']['tabs'] if t['text']==label]
        require(len(tabs)==1 and tabs[0]['enabled'],'Missing or ambiguous root tab '+label)
    other = navigate(root,'建设其他费')
    require(any(t['complete'] and t['rows'] for t in other['tables']),'No other expense table')
    candidates = [dict(owner=a['owner_class'],action=a['name'],text=a['text'],enabled=a['enabled'])
                  for a in other['navigation_inventory']['actions']
                  if any(word in a.get('text','') for word in ('导入','载入','模板','补充','插入','计算器'))]
    summary = navigate(root,'概算汇总')
    equipment=None
    if any(row['values'][0]=='SBGZF' and money(row['values'][2])!=0
           for t in summary['tables'] if t['headers']==['费用代码','费用名称','费用金额'] for row in t['rows']):
        require(len(bridge.records)+4<=48,'Insufficient read calls for equipment')
        equipment=navigate(root,'设备购置费')
    restored = observe(path)['capture']
    safe(restored)
    check_view(restored,path,'预算书')
    verify()
    require(scope(restored)==paths and table_content(restored)==table_content(before),
            'Budget or resource rows changed during fee collection')
    amounts_by_name = None
    from .native_investment_review import HEADERS as summary_headers
    expanded=any(row['row_path_session_only']=='/0/0/0' for table in summary['tables']
                 if table['headers']==summary_headers for row in table['rows'])
    if siblings or expanded:
        reviewed = result['review']['units']
        require(len(reviewed)==(2 if siblings else 1) and [v['path'] for v in reviewed]==paths, 'Unit scope mismatch')
        amounts_by_name = {v['path'][-1]:money(v['amount']) for v in reviewed}
    review = investment_summary(summary,fmt,sibling_amounts=amounts_by_name,
                               **(dict(equipment=equipment) if equipment is not None else {}))
    amounts = review['amounts']
    require(list(review['children'])==[path[1]],'Unreviewed project children')
    child = money(review['children'][path[1]])
    return dict(**(dict(equipment=equipment) if equipment is not None else {}),
                **(dict(sibling_measures=siblings) if siblings else {}),measures=measures,measure_context=context,other=other,summary=summary,
                investment_review=review,other_detail_verified=False,other_action_inventory=candidates,
                construction_numeric_match=(child==money(result['review']['project_amount'])==money(amounts['A'])-money(amounts['A2'])
                                            and result['amount_scopes']['parent_rows_match']),
                restored_budget_verified=True,source_equivalence_certified=False,
                business_dispatches=0,save_dispatches=0)
