#!/usr/bin/env python3
"""Synthetic durable context workflow through the existing pinned browser runner."""
from browser_acceptance.runtime import By, Keys, arguments, inspect_saved, scratch, enter_action as activate_context_action
from browser_navigation import refresh_page
import json
from urllib.parse import urlparse
from tests import assertion_scenarios as knowledge
from case_intelligence.matter_context import MatterContextService

def main():
    args = arguments()
    with scratch() as temporary:
        runtime = temporary/'runtime'
        context = knowledge.selected_note(runtime)
        app = knowledge.app_at(runtime)
        def journey(driver, record):
            path = f'/matters/{context["slug"]}/context'
            wait, body = driver.wait, driver.body
            def button(label, root=None):
                root = root or driver
                return next(e for e in root.find_elements(By.TAG_NAME,'button') if e.text == label)
            def activate(element):
                activate_context_action(driver, wait, element)
            def inspect(kind, identifier):
                driver.go(path + f'?kind={kind}&object_id={identifier}')
            driver.go(path)
            assert 'Working note about Alex' in body() and 'Unchanged' in body()
            assert 'Saved selections change answers only when' in body()
            record('Restart retains approved selection and explains explicit opt-in; selection operations call no generator')
            for identifier in (context['person'],context['other']):
                inspect('entity',identifier)
                activate(button('Use as context'))
                assert 'Saved selection' in body()
            assert len(driver.all_css('article[id^="selected-"]')) == 3
            assert context['person'] in body() and context['other'] in body()
            record('Two same-name identities are independently selected by stable ID; unavailable support stays labeled')
            driver.go(path)
            original_tab = driver.current_window_handle
            driver.switch_to.new_window('tab')
            driver.go(path)
            activate(button('Move up',driver.by_id('selected-'+context['other'])))
            driver.switch_to.window(original_tab)
            activate(button('Clear selection'))
            assert 'Your unsaved choice' in body() and 'another tab' in body()
            assert len(driver.all_css('article[id^="selected-"]')) == 3
            refresh_page(driver, wait)
            assert len(driver.all_css('article[id^="selected-"]')) == 3
            record('Concurrent tabs cannot overwrite a reorder; conflict retains the unsaved choice and current selection')
            bench = app.state.workbench
            matter = bench.matter(context['slug'],knowledge.ACTOR)
            entities = bench.entity_service(matter)
            entities.update(matter.matter_id,knowledge.ACTOR,context['person'],expected_revision=1,display_name='Alex Corrected')
            inspect('entity',context['person'])
            assert 'Review changes: version, record' in body()
            activate(button('Accept current basis'))
            assert 'Alex Corrected' in body()
            activate(button('Remove from context',driver.by_id('selected-'+context['person'])))
            refresh_page(driver, wait)
            assert not driver.find_elements(By.ID,'selected-'+context['person'])
            record('Source-record edits require explicit reapproval; explicit removal survives reload without re-add')
            inspect('entity',context['person'])
            activate(driver.find_element(By.LINK_TEXT,'Open original passage'))
            wait.until(lambda _: driver.find_elements(By.ID,'support-pane'))
            activate(driver.find_element(By.LINK_TEXT,'Return to review context'))
            assert urlparse(driver.current_url).path == path
            driver.go(path + f"?kind=entity&object_id={context['person']}")
            for _ in range(180):
                active = driver.switch_to.active_element
                if active.tag_name == 'button' and active.text == 'Use as context':
                    activate(active)
                    break
                active.send_keys(Keys.TAB)
            else:
                raise AssertionError('Approval control is not keyboard reachable')
            assert driver.by_id('selected-'+context['person'])
            record('Original passage returns to exact context inspection; native keyboard traversal and Enter save work')
            assertions = bench.assertion_service(matter)
            records, _ = assertions.list(matter.matter_id, knowledge.ACTOR)
            assertion_id = next(row['assertion_id'] for row in records if row['title'] == knowledge.TITLE)
            inspect('assertion', assertion_id)
            activate(button('Use as context'))
            entities.update(matter.matter_id, knowledge.ACTOR, context['person'],
                expected_revision=2, display_name='Alex Role Corrected', status='dismissed')
            inspect('assertion', assertion_id)
            assert 'Review changes: roles' in body()
            assert 'Recorded identity: Alex Example' in body() and 'Current identity: Alex Role Corrected' in body()
            assert 'Current human review: Dismissed' in body()
            activate(driver.find_element(By.LINK_TEXT, 'Inspect current role identity'))
            assert 'Alex Role Corrected' in body() and context['person'] in body()
            inspect('assertion', assertion_id)
            activate(button('Accept current basis'))
            from browser_appearance import APPEARANCES, select_appearance
            for mode, accent in APPEARANCES:
                theme = f'{mode}-{accent}'
                inspect('assertion', assertion_id)
                select_appearance(driver, wait, mode, accent)
                driver.no_overflow()
                driver.screenshot(f'context-{theme}-desktop.png')
            record('Changed role identity retains recorded name and current review status; explicit approval and six-palette inspection fit desktop')
            driver.viewport()
            inspect('assertion', assertion_id)
            driver.no_overflow()
            assert 'Recorded identity: Alex Example' in body() and 'Current human review: Dismissed' in body()
            inspect('entity',context['other'])
            driver.no_overflow()
            driver.screenshot('context-light-amber-mobile.png')
            activate(button('Remove from context',driver.by_id('selected-'+context['other'])))
            driver.no_overflow()
            assert not driver.find_elements(By.ID,'selected-'+context['other'])
            record('390-pixel mobile inspection preserves complete support labels and usable removal controls')
            # C uses a deterministic transport fixture, not a real model gate.
            from case_intelligence import generation
            from case_intelligence.generation import GroundedGenerationService, OpenAICompatibleGenerator
            class SyntheticClient(OpenAICompatibleGenerator):
                @property
                def available(self):
                    return True
            original_transport = generation._bounded_json_request
            def synthetic_transport(url, payload, **kwargs):
                if url.endswith('/tokenize'):
                    return dict(count=2400, max_model_len=8192, tokens=list(range(2400)))
                import re
                passages = re.findall(r'\[(S\d+)\] \[DOCUMENT\] [^\n]+\n([^\n]+)', payload['messages'][1]['content'])
                claims = [dict(text=text.split('. ')[0]+('.' if not text.split('. ')[0].endswith('.') else ''), evidence_ids=[identifier]) for identifier,text in passages[:2]]
                answer = dict(answerable=True,claims=claims,limitation=None,missing_information='')
                return dict(model='synthetic-browser-model',usage=dict(prompt_tokens=2400),choices=[dict(message=dict(content=json.dumps(answer)))])
            generation._bounded_json_request = synthetic_transport
            try:
                bench.generator = GroundedGenerationService(SyntheticClient('http://127.0.0.1:18080','synthetic-browser-model',disable_thinking=True))
                service = MatterContextService(bench.assertion_service(matter))
                selection, _ = service.inspect(matter.matter_id,knowledge.ACTOR)
                service.change(matter.matter_id,knowledge.ACTOR,expected_revision=selection['revision'],action='clear')
                selection,candidate = service.inspect(matter.matter_id,knowledge.ACTOR,kind='assertion',object_id=assertion_id)
                service.change(matter.matter_id,knowledge.ACTOR,expected_revision=selection['revision'],action='add',kind='assertion',object_id=assertion_id,approval=candidate['approval'])
                conversation = bench.workspace.create_conversation(matter.matter_id, 'Synthetic C new conversation', actor_id=knowledge.ACTOR)
                driver.execute_cdp_cmd('Emulation.clearDeviceMetricsOverride',{})
                driver.go(f"/matters/{context['slug']}?conversation={conversation.conversation_id}")
                driver.css('.composer-notebook-context > summary').send_keys(Keys.ENTER)
                checkbox = driver.find_element(By.NAME,'use_saved_context')
                assert not checkbox.is_selected()
                checkbox.send_keys(Keys.SPACE)
                question = driver.by_id('matter-question')
                question.send_keys('What do Morgan Sample and Riley Demo say about the parcel delivery?')
                driver.css('button.ask-button').send_keys(Keys.ENTER)
                wait.until(lambda _: 'Context supplied for this answer' in body())
                assert 'Morgan Sample' in body() and 'Riley Demo' in body()
                assert not driver.find_element(By.NAME,'use_saved_context').is_selected()
                record('C is off by default; keyboard submission in a new conversation retains competing originals and a supplied-context notice')
                details = next(e for e in driver.find_elements(By.TAG_NAME,'summary') if e.text == 'Context supplied for this answer')
                details.send_keys(Keys.ENTER)
                activate(driver.find_element(By.LINK_TEXT,'Inspect as-submitted context, current changes and actual dispatch manifest'))
                assert 'As submitted' in body() and 'tokenization' in body() and 'generation' in body()
                driver.no_overflow()
                driver.viewport()
                for detail in driver.all_css('main details'):
                    detail.find_element(By.TAG_NAME,'summary').send_keys(Keys.ENTER)
                driver.no_overflow()
                assert 'runtime window 8192' in body()
                driver.screenshot('context-supplied-mobile.png')
                activate(driver.find_elements(By.LINK_TEXT,'Open original passage')[0])
                assert driver.by_id('support-pane')
                record('C receipt exposes exact dispatch and budget, complete submitted groups and original navigation at 390 pixels; mocks do not qualify model quality')
            finally:
                generation._bounded_json_request = original_transport
        inspect_saved(app, args, journey, stale=True)

if __name__ == '__main__':
    main()
