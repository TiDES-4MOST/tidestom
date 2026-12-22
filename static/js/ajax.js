document.addEventListener("DOMContentLoaded", function() {
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

	async function waitForNGSFJob(jobId) {
	  const maxAttempts = 900; // 30 minutes, polling every 2 seconds
	
	  for (let attempt = 0; attempt < maxAttempts; attempt++) {
		const response = await fetch(
		  `marshal/ngsf/job-status/${encodeURIComponent(jobId)}/`
		);
	
		const job = await response.json();
	
		if (!response.ok) {
		  throw new Error(job.error || "Could not retrieve NGSF job status");
		}
	
		if (job.status === "completed") {
		  return job;
		}
	
		if (job.status === "failed") {
		  throw new Error(
			job.error || job.message || "NGSF fitting failed"
		  );
		}
	
		await sleep(2000);
	  }
	
	  throw new Error("NGSF fitting timed out while waiting for completion");
	}
  function renderSNIDTable(rows, targetId, filePath) {
    if (!rows.length) return "<p>No data</p>";

    let html = "<div class='table-responsive table-scroll'>";
    html += "<table class='table table-hover table-sm table-bordered'>";
    const keys = Object.keys(rows[0]);

    // header
    html += "<thead><tr>";
    keys.forEach(k => { html += `<th>${k}</th>`; });
    html += "</tr></thead><tbody>";

    // rows
    rows.forEach((row, index) => {
      html += "<tr>";
      keys.forEach(k => {
		  if (k === "sn") {
			  const encodedPath = encodeURIComponent(filePath)
			  html += `<td><a hx-get="/marshal/target_spectroscopy/${targetId}/?snid_path=${encodedPath}&snid_index=${index}" hx-target="#spectroscopy" hx-trigger="click">${row[k]}</a></td>`;
		   } else {
				html += `<td>${row[k]}</td>`;
		   }
	  });
      html += "</tr>";
    });

    html += "</tbody></table></div>";
    return html;
  }
  
  function renderNGSFTable(rows) {
    if (!rows.length) return "<p>No data</p>";

    let html = "<div class='table-responsive table-scroll'>";
    html += "<table class='table table-hover table-sm table-bordered'>";
    const keys = Object.keys(rows[0]);

    // header
    html += "<thead><tr>";
    keys.forEach(k => { html += `<th>${k}</th>`; });
    html += "</tr></thead><tbody>";

    // rows
    rows.forEach(row => {
      html += "<tr>";
      keys.forEach(k => {html += `<td>${row[k]}</td>`; });
      html += "</tr>";
    });

    html += "</tbody></table></div>";
    return html;
  }

  document.querySelectorAll(".ajax-form").forEach(form => {
    const resultDiv = document.getElementById(form.dataset.resultId);
    const submitBtn = form.querySelector('button[type="submit"], input[type="submit"]');

    form.addEventListener("submit", async function(e) {
      e.preventDefault();
      if (form.dataset.submitting === "true") return false; // prevent double submission
      form.dataset.submitting = "true";

      const formData = new FormData(form);

      // Multi-selects
      form.querySelectorAll("select[multiple]").forEach(select => {
        Array.from(select.selectedOptions).forEach(option => {
          formData.append(select.name, option.value);
        });
      });

      // Checkboxes
      form.querySelectorAll('input[type="checkbox"]').forEach(cb => {
        formData.set(cb.name, cb.checked ? "true" : "false");
      });

      // Disable form + spinner
      form.classList.add("form-disabled");
      let originalText = submitBtn.innerHTML;
      submitBtn.disabled = true;
      submitBtn.innerHTML = '<span class="spinner"></span>';

      try {
        const response = await fetch(form.action, { method: "POST", body: formData });
        const json = await response.json();

        if (json.success) {
          // Render table
          if (json.data?.data?.table) {
            console.log("Success!!");
          }

          // SNID-specific HTMX
          if (form.id === "snid-form") {
          	console.log('Sending SNID fits...');
            const filePath = json.data.data.file_path;
            const container = document.getElementById('spectroscopy');
            const targetId = container.dataset.targetId;
	    if (json.data?.data?.table) {
              resultDiv.innerHTML = renderSNIDTable(json.data.data.table, targetId, filePath);
              htmx.process(resultDiv);
            }
            
            htmx.ajax('GET',
              `/marshal/target_spectroscopy/${targetId}/?snid_path=${encodeURIComponent(filePath)}`,
              { target: '#spectroscopy' }
            );
          }

		// NGSF-specific HTMX
		if (form.id === "ngsf-form") {
		  resultDiv.innerHTML = "<p>NGSF job submitted. Waiting for fitting to complete...</p>";
		
		  const jobId = json.data.job_id;
		
		  if (!jobId) {
			throw new Error("NGSF API did not return a job ID");
		  }
		
		  const job = await waitForNGSFJob(jobId);
		
		  // The completed job should contain the fitting result.
		  const result = job.result;
		
		  if (!result || !result.file_path) {
			throw new Error("NGSF job completed but no output file path was returned");
		  }
		
		  const filePath = result.file_path;
		
		  const container = document.getElementById('spectroscopy');
		  const targetId = container.dataset.targetId;
		
		  if (result.table) {
			resultDiv.innerHTML = renderNGSFTable(result.table);
		  }
		
		  htmx.ajax(
			'GET',
			`/marshal/target_spectroscopy/${targetId}/?ngsf_path=${encodeURIComponent(filePath)}`,
			{ target: '#spectroscopy' }
		  );
		}

        } else {
          resultDiv.innerHTML = `<p style="color:red;">Error: ${json.error || JSON.stringify(json.errors)}</p>`;
        }

      } catch (err) {
        resultDiv.innerHTML = `<p style="color:red;">AJAX failed: ${err}</p>`;
        console.error(err);
      } finally {
        delete form.dataset.submitting;
        form.classList.remove("form-disabled");
        submitBtn.disabled = false;
        submitBtn.innerHTML = originalText;
      }

      return false;
    });
  });

});

