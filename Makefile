.PHONY: dev backend frontend test install
install:
	cd backend && pip install -r requirements.txt
	cd frontend && npm install
backend:
	cd backend && python -m uvicorn app.main:app --reload --port 8620
frontend:
	cd frontend && npm run dev
dev:
	$(MAKE) backend & $(MAKE) frontend
test:
	cd backend && python -m pytest tests -x -q
