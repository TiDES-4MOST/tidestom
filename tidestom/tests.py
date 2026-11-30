from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.template import Context, Engine
from django.test import SimpleTestCase

from tidestom.views import MyTargetDetailView


class ClassificationOverviewTests(SimpleTestCase):
	@patch('tidestom.views.TidesTarget.objects')
	@patch('tidestom.views.Tag.objects')
	@patch('tidestom.views.HumanClassification.objects')
	@patch('tidestom.views.PipelineClassificationSnid.objects')
	@patch('tidestom.views.PipelineClassificationSuperfit.objects')
	@patch('tidestom.views.PipelineClassificationGlobal.objects')
	@patch('tidestom.views.TidesSpec.objects')
	@patch('django.views.generic.detail.DetailView.get_context_data', return_value={})
	def test_ngsf_is_selected_by_target_and_spectrum(
		self, base_context, spectra, global_classes, ngsf_classes, snid_classes,
		human_classes, tags, targets,
	):
		target = SimpleNamespace(pk=123)
		specs = [SimpleNamespace(tides_specid=11, obs_date=None),
				 SimpleNamespace(tides_specid=22, obs_date=None)]
		spectra.filter.return_value.order_by.return_value = specs
		human_classes.filter.return_value.exists.return_value = False
		global_classes.filter.return_value.values.return_value.annotate.return_value.order_by.return_value.first.return_value = None
		global_classes.filter.return_value.order_by.return_value.first.return_value = None
		snid_classes.filter.return_value.order_by.return_value.first.return_value = None
		ngsf = SimpleNamespace(sn_type='Ibc', z=0.01, probability=0.439, version='')
		ngsf_classes.filter.return_value.order_by.return_value.first.side_effect = [ngsf, None]
		targets.annotate.side_effect = RuntimeError('skip navigation lookup')

		view = MyTargetDetailView()
		view.get_object = lambda: target
		context = view.get_context_data()

		self.assertEqual(context['pipeline_classifications'][0]['ngsf'], ngsf)
		self.assertIsNone(context['pipeline_classifications'][1]['ngsf'])
		self.assertEqual(ngsf_classes.filter.call_count, 2)
		ngsf_classes.filter.assert_any_call(tides=target, tides_specid=11)
		ngsf_classes.filter.assert_any_call(tides=target, tides_specid=22)

	def render_per_spectrum(self, item):
		source = (Path(settings.BASE_DIR) / 'templates' / 'target_detail.html').read_text()
		start = source.index('<div class="pclass-detail"')
		end = source.index('{% endfor %}', start)
		template = Engine().from_string(source[start:end])
		return template.render(Context({'item': item}))

	def test_ngsf_and_snid_render_in_order_with_zero_values(self):
		output = self.render_per_spectrum({
			'specid': 11,
			'global': {'sn_type': 'Ibc'},
			'ngsf': {'sn_type': 'Ibc', 'z': 0.0, 'probability': 0.0},
			'snid': {'sn_type': 'Ia', 'probability': 4.81},
		})
		self.assertLess(output.index('Global:'), output.index('NGSF:'))
		self.assertLess(output.index('NGSF:'), output.index('SNID:'))
		self.assertIn('<strong>Probability:</strong> 0.000', output)
		self.assertIn('<strong>Redshift:</strong> 0.000', output)
		self.assertIn('<strong>rlap:</strong> 4.810', output)

	def test_missing_ngsf_is_explicit(self):
		output = self.render_per_spectrum({'specid': 11, 'ngsf': None})
		self.assertIn('No NGSF classification.', output)

	def test_latest_snid_uses_rlap_label(self):
		path = Path(settings.BASE_DIR) / 'custom_code' / 'templates' / 'custom_code' / 'partials' / 'target_classifications.html'
		source = path.read_text().replace('{% load static %}', '')
		template = Engine().from_string(source)
		output = template.render(Context({'snid_classifications': [{'sn_type': 'Ia', 'probability': 4.81}]}))
		self.assertIn('<strong>rlap:</strong> 4.81', output)
