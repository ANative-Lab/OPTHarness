def rank(rows): return sorted(rows,key=lambda x:x.get("optimized_score",0),reverse=True)
