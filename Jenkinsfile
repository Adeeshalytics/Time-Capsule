pipeline {
  agent { label 'docker' }
  options {
    timeout(time: 45, unit: 'MINUTES')
    disableConcurrentBuilds(abortPrevious: true)
  }
  stages {
    stage('Checks') {
      parallel {
        stage('Python') {
          steps {
            sh 'uv sync --locked'
            sh 'uv run --no-sync ruff check . && uv run --no-sync ruff format --check . && uv run --no-sync mypy'
            sh 'uv run --no-sync capsule build --check'
          }
        }
        stage('Review screen') {
          steps {
            dir('review-ui') { sh 'npm ci && npm run check && npm test && npm run build' }
          }
        }
        stage('Deployment files') {
          steps { sh 'make check-deploy' }
        }
      }
    }
    stage('Breaking definitions') {
      when { changeRequest() }
      steps {
        sh '''
          git fetch --quiet --depth 1 origin "$CHANGE_TARGET"
          git show FETCH_HEAD:generated/context.lock.json > old.lock.json
          uv run --no-sync capsule diff old.lock.json
        '''
      }
    }
    stage('Tests') {
      steps {
        sh 'docker compose --profile full up --build --detach --wait'
        sh 'uv run --no-sync pytest -n auto --junitxml=results.xml'
      }
    }
    stage('Image') {
      steps {
        sh 'docker build -t time-capsule:$BUILD_NUMBER .'
        sh 'trivy image --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 time-capsule:$BUILD_NUMBER'
      }
    }
  }
  post {
    always {
      junit allowEmptyResults: true, testResults: 'results.xml'
      sh 'docker compose --profile full down --volumes'
    }
  }
}
