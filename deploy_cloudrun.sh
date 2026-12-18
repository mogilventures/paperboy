#!/bin/bash

set -e

PROJECT_ID="${GCP_PROJECT_ID:-}"
SERVICE_NAME="${SERVICE_NAME:-paperboy}"
REGION="${REGION:-us-central1}"
IMAGE_NAME="${IMAGE_NAME:-paperboy}"
MEMORY="${MEMORY:-512Mi}"  # Reduced from 1Gi - sufficient for lightweight version
CPU="${CPU:-1}"
MIN_INSTANCES="${MIN_INSTANCES:-0}"
MAX_INSTANCES="${MAX_INSTANCES:-50}"  # Need 50 instances for 50 concurrent requests
CONCURRENCY="${CONCURRENCY:-5}"       # Increased from 1 with Supabase state management

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

echo -e "${GREEN}🚀 Deploying Paperboy to Cloud Run${NC}"

if [ -z "$PROJECT_ID" ]; then
    echo -e "${RED}❌ Error: GCP_PROJECT_ID environment variable is not set${NC}"
    echo "Please set it with: export GCP_PROJECT_ID=your-project-id"
    exit 1
fi

if ! command -v gcloud &> /dev/null; then
    echo -e "${RED}❌ Error: gcloud CLI is not installed${NC}"
    echo "Please install it from: https://cloud.google.com/sdk/docs/install"
    exit 1
fi

if ! gcloud auth list --filter=status:ACTIVE --format="value(account)" &> /dev/null; then
    echo -e "${RED}❌ Error: Not authenticated with gcloud${NC}"
    echo "Please run: gcloud auth login"
    exit 1
fi

echo -e "${YELLOW}📋 Setting project to: $PROJECT_ID${NC}"
gcloud config set project "$PROJECT_ID"

echo -e "${YELLOW}🔧 Enabling required APIs...${NC}"
gcloud services enable run.googleapis.com \
    containerregistry.googleapis.com \
    cloudbuild.googleapis.com \
    secretmanager.googleapis.com

if [ ! -f "config/.env" ]; then
    echo -e "${RED}❌ Error: config/.env file not found${NC}"
    echo "Please create config/.env with required environment variables"
    exit 1
fi

echo -e "${YELLOW}🔐 Creating secrets in Secret Manager...${NC}"

create_or_update_secret() {
    local secret_name=$1
    local secret_value=$2
    
    if gcloud secrets describe "$secret_name" --project="$PROJECT_ID" &> /dev/null; then
        echo "Secret $secret_name already exists, updating..."
        echo -n "$secret_value" | gcloud secrets versions add "$secret_name" --data-file=-
    else
        echo "Creating secret $secret_name..."
        echo -n "$secret_value" | gcloud secrets create "$secret_name" --data-file=- --replication-policy="automatic"
    fi
}

while IFS='=' read -r key value; do
    [[ -z "$key" || "$key" =~ ^# ]] && continue
    value="${value%\"}"
    value="${value#\"}"
    create_or_update_secret "$key" "$value"
done < config/.env

if [ ! -z "$NEWSAPI_KEY" ]; then
    create_or_update_secret "NEWSAPI_KEY" "$NEWSAPI_KEY"
fi

if [ ! -z "$TAVILY_API_KEY" ]; then
    create_or_update_secret "TAVILY_API_KEY" "$TAVILY_API_KEY"
fi

if [ ! -z "$SUPABASE_URL" ]; then
    create_or_update_secret "SUPABASE_URL" "$SUPABASE_URL"
fi

if [ ! -z "$SUPABASE_KEY" ]; then
    create_or_update_secret "SUPABASE_KEY" "$SUPABASE_KEY"
fi

echo -e "${YELLOW}🏗️  Building container image...${NC}"
gcloud builds submit \
    --tag "gcr.io/$PROJECT_ID/$IMAGE_NAME" \
    --timeout=20m

echo -e "${YELLOW}🚀 Deploying to Cloud Run...${NC}"

ENV_VARS=""
while IFS='=' read -r key value; do
    [[ -z "$key" || "$key" =~ ^# ]] && continue
    ENV_VARS="${ENV_VARS}${key}=projects/$PROJECT_ID/secrets/$key:latest,"
done < config/.env

ENV_VARS="${ENV_VARS}USE_LIGHTWEIGHT=true,"
ENV_VARS="${ENV_VARS}SHUTDOWN_TIMEOUT=30,"
ENV_VARS="${ENV_VARS}CACHE_TTL=3600,"
ENV_VARS="${ENV_VARS}PORT=8080"

if [ ! -z "$SUPABASE_URL" ]; then
    ENV_VARS="${ENV_VARS},SUPABASE_URL=projects/$PROJECT_ID/secrets/SUPABASE_URL:latest"
fi

if [ ! -z "$SUPABASE_KEY" ]; then
    ENV_VARS="${ENV_VARS},SUPABASE_KEY=projects/$PROJECT_ID/secrets/SUPABASE_KEY:latest"
fi

gcloud run deploy "$SERVICE_NAME" \
    --image "gcr.io/$PROJECT_ID/$IMAGE_NAME" \
    --platform managed \
    --region "$REGION" \
    --memory "$MEMORY" \
    --cpu "$CPU" \
    --min-instances "$MIN_INSTANCES" \
    --max-instances "$MAX_INSTANCES" \
    --concurrency "$CONCURRENCY" \
    --timeout 3600 \
    --no-allow-unauthenticated \
    --set-secrets="$ENV_VARS" \
    --service-account "$SERVICE_NAME@$PROJECT_ID.iam.gserviceaccount.com" 2>/dev/null || {
        echo -e "${YELLOW}Service account doesn't exist, deploying without it...${NC}"
        gcloud run deploy "$SERVICE_NAME" \
            --image "gcr.io/$PROJECT_ID/$IMAGE_NAME" \
            --platform managed \
            --region "$REGION" \
            --memory "$MEMORY" \
            --cpu "$CPU" \
            --min-instances "$MIN_INSTANCES" \
            --max-instances "$MAX_INSTANCES" \
            --concurrency "$CONCURRENCY" \
            --timeout 3600 \
            --no-allow-unauthenticated \
            --set-secrets="$ENV_VARS"
    }

SERVICE_URL=$(gcloud run services describe "$SERVICE_NAME" \
    --platform managed \
    --region "$REGION" \
    --format 'value(status.url)')

echo -e "${GREEN}✅ Deployment complete!${NC}"
echo -e "${GREEN}Service URL: $SERVICE_URL${NC}"
echo ""
echo -e "${YELLOW}📝 Next steps:${NC}"
echo "1. Create the required Supabase tables (see supabase_setup.sql)"
echo "2. To allow public access: gcloud run services add-iam-policy-binding $SERVICE_NAME --member=\"allUsers\" --role=\"roles/run.invoker\" --region=$REGION"
echo "3. To test the API: curl -H \"X-API-Key: YOUR_API_KEY\" $SERVICE_URL/docs"
echo "4. To view logs: gcloud logging read \"resource.type=cloud_run_revision AND resource.labels.service_name=$SERVICE_NAME\" --limit 50"
echo "5. To check metrics: curl -H \"X-API-Key: YOUR_API_KEY\" $SERVICE_URL/metrics"