CHART := deploy/helm/time-capsule
TEST_VALUES := --set demo.enabled=true --set monitoring.enabled=true --set ingress.enabled=true --set kafkaServers=kafka:9092

.PHONY: check-deploy
check-deploy:
	cmp deploy/monitoring/alerts.yaml $(CHART)/files/alerts.yaml
	cmp deploy/monitoring/dashboard.json $(CHART)/files/dashboard.json
	helm lint --strict $(CHART) $(TEST_VALUES)
	helm template capsule $(CHART) $(TEST_VALUES) | docker run --rm -i ghcr.io/yannh/kubeconform:v0.8.0 -strict -summary -skip ServiceMonitor,PrometheusRule
	docker run --rm --entrypoint promtool -v "$(CURDIR)/deploy/monitoring:/rules:ro" -w /rules prom/prometheus:v3.17.0 test rules alerts_test.yaml
	terraform -chdir=deploy/terraform fmt -check
	terraform -chdir=deploy/terraform init -backend=false -input=false
	terraform -chdir=deploy/terraform validate
