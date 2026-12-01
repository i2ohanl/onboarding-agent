"""Policy ingestion and search (component 3).

upload -> parsing -> chunking -> embedding -> store (MongoDB vector index);
search_policies() filters by the employee's attributes and ranks by similarity.
"""
