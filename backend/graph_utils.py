"""
graph_utils.py — shared by Duo A and Duo B.
Builds the transaction graph once and exposes get_nearest_vasp() for the /score endpoint.
"""
import os
from pathlib import Path
import random
import pandas as pd
import networkx as nx

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent

EDGELIST_CANDIDATE_PATHS = [
    REPO_ROOT / "data" / "elliptic_txs_edgelist.csv",
    BASE_DIR / "data" / "elliptic_txs_edgelist.csv",
    BASE_DIR / "elliptic_txs_edgelist.csv",
    REPO_ROOT / "elliptic_txs_edgelist.csv",
    Path("data") / "elliptic_txs_edgelist.csv",
    Path("elliptic_txs_edgelist.csv"),
]


def build_graph(edgelist_path=None):
    """Build and return the directed transaction graph from edgelist CSV."""
    target_path = None
    if edgelist_path and Path(edgelist_path).is_file():
        target_path = Path(edgelist_path)
    else:
        for p in EDGELIST_CANDIDATE_PATHS:
            if p.is_file():
                target_path = p
                break

    if not target_path:
        print("Warning: elliptic_txs_edgelist.csv not found.")
        return None

    try:
        edges_df = pd.read_csv(target_path)
        graph = nx.from_pandas_edgelist(
            edges_df,
            source=edges_df.columns[0],
            target=edges_df.columns[1],
            create_using=nx.DiGraph(),
        )
        # Precompute and cache undirected graph for fast shortest-path lookups
        graph._undirected = graph.to_undirected()
        print(f"Built transaction graph with {graph.number_of_nodes()} nodes and {graph.number_of_edges()} edges.")
        return graph
    except Exception as e:
        print(f"Failed to build graph from {target_path}: {e}")
        return None


def build_known_vasps(graph, n=8, seed=42):
    """Generate deterministic placeholder VASP mapping from graph sample nodes."""
    if graph is None or graph.number_of_nodes() == 0:
        return {}
    random.seed(seed)
    sample_nodes = random.sample(list(graph.nodes()), min(n, graph.number_of_nodes()))
    return {node: f"known_vasp_{i+1}" for i, node in enumerate(sample_nodes)}


def get_nearest_vasp(wallet_id, graph, known_vasps):
    """
    Returns (nearest_vasp_name, hop_count, confidence) for wallet_id.
    confidence: 'high' if hops<=2, 'medium' if hops<=5, else 'low'.
    """
    if graph is None or known_vasps is None:
        return "unidentified", None, "low"

    # Handle type conversions if wallet_id is str and graph nodes are int (or vice versa)
    target_node = wallet_id
    if target_node not in graph:
        try:
            int_node = int(wallet_id)
            if int_node in graph:
                target_node = int_node
        except (ValueError, TypeError):
            pass
        if target_node not in graph:
            str_node = str(wallet_id)
            if str_node in graph:
                target_node = str_node

    if target_node not in graph:
        return "unidentified", None, "low"

    undirected = getattr(graph, "_undirected", None)
    if undirected is None:
        undirected = graph.to_undirected()
        graph._undirected = undirected

    best_name, best_hops = None, None
    for vasp_node, vasp_name in known_vasps.items():
        if vasp_node not in graph:
            continue
        try:
            hops = nx.shortest_path_length(undirected, source=target_node, target=vasp_node)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            continue
        if best_hops is None or hops < best_hops:
            best_hops, best_name = hops, vasp_name

    if best_name is None:
        return "unidentified", None, "low"

    confidence = "high" if best_hops <= 2 else ("medium" if best_hops <= 5 else "low")
    return best_name, best_hops, confidence


def get_subgraph(wallet_id, graph, known_vasps, classes_df, hops=2, max_nodes=40, max_fanout=6):
    """
    Performs a BFS outward from wallet_id on the existing undirected transaction graph,
    capped at max_nodes total nodes and max_fanout new neighbors expanded per node.

    Args:
        wallet_id: The queried wallet address or transaction ID.
        graph: NetworkX DiGraph or Graph.
        known_vasps: Dict mapping node -> VASP name.
        classes_df: DataFrame or mapping containing class labels for txIds.
        hops: Maximum BFS depth outward from wallet_id (default: 2).
        max_nodes: Maximum total nodes to return in the subgraph (default: 40).
        max_fanout: Maximum new neighbors expanded per node (default: 6).

    Returns:
        dict: {"nodes": [...], "edges": [...]} or None if wallet_id not found in graph.
    """
    if graph is None:
        return None

    # Resolve wallet_id to the exact node identifier type in the graph
    target_node = wallet_id
    if target_node not in graph:
        try:
            int_node = int(wallet_id)
            if int_node in graph:
                target_node = int_node
        except (ValueError, TypeError):
            pass
        if target_node not in graph:
            str_node = str(wallet_id)
            if str_node in graph:
                target_node = str_node

    if target_node not in graph:
        return None

    undirected = getattr(graph, "_undirected", None)
    if undirected is None:
        undirected = graph.to_undirected()
        graph._undirected = undirected

    from collections import deque
    queue = deque([(target_node, 0)])
    visited_set = {target_node}
    visited_nodes = [target_node]

    while queue and len(visited_set) < max_nodes:
        curr_node, curr_hop = queue.popleft()
        if curr_hop >= hops:
            continue

        try:
            neighbors = list(undirected.neighbors(curr_node))
        except Exception:
            neighbors = []

        new_neighbors = [nbr for nbr in neighbors if nbr not in visited_set]
        expanded_neighbors = new_neighbors[:max_fanout]

        for nbr in expanded_neighbors:
            if len(visited_set) >= max_nodes:
                break
            visited_set.add(nbr)
            visited_nodes.append(nbr)
            queue.append((nbr, curr_hop + 1))

    # Helper function to look up class label for a node
    def resolve_label(node):
        if classes_df is None:
            return "unknown"
        str_id = str(node)
        val = None

        if isinstance(classes_df, dict):
            val = classes_df.get(str_id) or classes_df.get(node)
        elif hasattr(classes_df, "index") and str_id in classes_df.index and "class" in classes_df.columns:
            row = classes_df.loc[str_id]
            if isinstance(row, pd.DataFrame):
                val = row["class"].iloc[0]
            else:
                val = row["class"]
        elif hasattr(classes_df, "index") and node in classes_df.index and "class" in classes_df.columns:
            row = classes_df.loc[node]
            if isinstance(row, pd.DataFrame):
                val = row["class"].iloc[0]
            else:
                val = row["class"]
        elif hasattr(classes_df, "columns") and "txId" in classes_df.columns and "class" in classes_df.columns:
            match = classes_df[classes_df["txId"].astype(str) == str_id]
            if not match.empty:
                val = match["class"].iloc[0]

        val_str = str(val).strip().lower() if val is not None else "unknown"
        if val_str in ("1", "illicit"):
            return "illicit"
        elif val_str in ("2", "licit"):
            return "licit"
        else:
            return "unknown"

    # Build node list
    nodes = []
    for node in visited_nodes:
        vasp_name = None
        if known_vasps:
            vasp_name = known_vasps.get(node)
            if vasp_name is None:
                vasp_name = known_vasps.get(str(node))
            if vasp_name is None:
                try:
                    vasp_name = known_vasps.get(int(node))
                except (ValueError, TypeError):
                    pass

        is_vasp = vasp_name is not None
        is_target = (str(node) == str(target_node))
        lbl = resolve_label(node)

        nodes.append({
            "id": str(node),
            "label": lbl,
            "is_target": is_target,
            "is_vasp": is_vasp,
            "vasp_name": vasp_name if is_vasp else None,
        })

    # Build edge list from induced subgraph of visited nodes
    sub_undirected = undirected.subgraph(visited_set)
    edges = []
    seen_edges = set()
    for u, v in sub_undirected.edges():
        u_str = str(u)
        v_str = str(v)
        # Orient edge based on original directed graph if applicable
        if hasattr(graph, "has_edge") and graph.has_edge(v, u) and not graph.has_edge(u, v):
            src, tgt = v_str, u_str
        else:
            src, tgt = u_str, v_str

        edge_key = (src, tgt)
        if edge_key not in seen_edges:
            seen_edges.add(edge_key)
            edges.append({
                "source": src,
                "target": tgt,
            })

    return {
        "nodes": nodes,
        "edges": edges,
    }

